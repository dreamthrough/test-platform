"""Project knowledge documents (PRD, business rules, architecture notes) for deeper Agent understanding."""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from ..project_memory import contains_private_value
from ..runtime import rt
from ..security import AuthContext, require_project
from ..services.knowledge import delete_doc_chunks, replace_doc_chunks, search_doc_chunks

router = APIRouter()

MAX_PROJECT_DOC_BYTES = 512 * 1024  # 512 KB UTF-8 text per document
DocType = Literal["prd", "business_rule", "architecture", "api_note", "other"]
ALLOWED_DOC_TYPES = {"prd", "business_rule", "architecture", "api_note", "other"}
ALLOWED_EXTENSIONS = {".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".csv"}


def _summarize_doc_content(text: str, limit: int = 240) -> str:
    lines = []
    for raw in text.splitlines():
        cleaned = re.sub(r"^[#>*\-\s]+", "", raw.strip()).strip()
        if cleaned:
            lines.append(cleaned)
        if sum(len(x) for x in lines) >= limit:
            break
    joined = " · ".join(lines)
    return joined[:limit] + ("…" if len(joined) > limit else "")


def _doc_wire(row, *, include_content: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row["id"],
        "projectId": row["project_id"],
        "title": row["title"],
        "docType": row["doc_type"],
        "sourceName": row["source_name"] or "",
        "summary": row["summary"] or "",
        "charCount": row["char_count"],
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }
    if include_content:
        data["content"] = row["content_text"] or ""
    return data


def upsert_project_doc(
    connection,
    *,
    project_id: str,
    title: str,
    content_text: str,
    doc_type: str = "prd",
    source_name: str = "",
    created_by: str | None = None,
) -> tuple[dict[str, Any], bool]:
    clean_title = (title or "").strip()[:160]
    clean_content = (content_text or "").strip()
    if not clean_title:
        raise ValueError("文档标题不能为空")
    if not clean_content:
        raise ValueError("文档内容不能为空")
    if "\x00" in clean_content:
        raise ValueError("不支持二进制文件，请上传 UTF-8 文本格式（如 .md / .txt / .yaml / .json）")
    if len(clean_content.encode("utf-8")) > MAX_PROJECT_DOC_BYTES:
        raise ValueError("单个项目文档不能超过 512 KB")
    if contains_private_value(clean_content):
        raise ValueError("文档内容疑似包含明文密码/Token/密钥，请脱敏后再导入")
    normalized_type = doc_type if doc_type in ALLOWED_DOC_TYPES else "other"
    content_hash = hashlib.sha256(clean_content.encode("utf-8")).hexdigest()
    summary = _summarize_doc_content(clean_content)
    ts = rt.now()

    existing = connection.execute(
        "SELECT * FROM project_docs WHERE project_id=? AND content_sha256=? LIMIT 1",
        (project_id, content_hash),
    ).fetchone()
    if existing:
        connection.execute(
            """UPDATE project_docs SET title=?, doc_type=?, source_name=?, summary=?, updated_at=?
               WHERE id=? AND project_id=?""",
            (clean_title, normalized_type, source_name or existing["source_name"], summary, ts, existing["id"], project_id),
        )
        replace_doc_chunks(connection, doc_id=existing["id"], project_id=project_id, content_text=clean_content)
        updated = connection.execute("SELECT * FROM project_docs WHERE id=?", (existing["id"],)).fetchone()
        return _doc_wire(updated), True

    doc_id = uuid.uuid4().hex[:12]
    connection.execute(
        """INSERT INTO project_docs
           (id, project_id, title, doc_type, source_name, content_text, summary, char_count, content_sha256, created_by, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            doc_id, project_id, clean_title, normalized_type, source_name,
            clean_content, summary, len(clean_content), content_hash, created_by, ts, ts,
        ),
    )
    replace_doc_chunks(connection, doc_id=doc_id, project_id=project_id, content_text=clean_content)
    created = connection.execute("SELECT * FROM project_docs WHERE id=?", (doc_id,)).fetchone()
    return _doc_wire(created), False


def load_project_docs_summary(connection, project_id: str, *, limit: int = 8) -> list[dict[str, Any]]:
    try:
        rows = connection.execute(
            """SELECT id, title, doc_type, summary, char_count
               FROM project_docs WHERE project_id=?
               ORDER BY updated_at DESC, id DESC LIMIT ?""",
            (project_id, limit),
        ).fetchall()
    except Exception:
        return []
    return [
        {
            "id": r["id"],
            "title": r["title"],
            "docType": r["doc_type"],
            "summary": r["summary"],
            "charCount": r["char_count"],
        }
        for r in rows
    ]


class ProjectDocPayload(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    docType: DocType = "prd"
    content: str = Field(min_length=1)
    sourceName: str = ""


@router.get("/api/project-docs")
def list_project_docs(
    docType: str | None = None,
    query: str = "",
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    q = (query or "").strip().lower()
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM project_docs WHERE project_id=? ORDER BY updated_at DESC, id DESC",
            (auth.project_id,),
        ).fetchall()
    items = []
    for row in rows:
        if docType and row["doc_type"] != docType:
            continue
        if q and q not in f"{row['title']} {row['summary']} {row['source_name']}".lower():
            continue
        items.append(_doc_wire(row))
    return {"items": items}


@router.get("/api/project-docs/search")
def search_project_docs(
    q: str = "",
    docType: str | None = None,
    limit: int = 6,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    with rt.db() as connection:
        hits = search_doc_chunks(connection, auth.project_id, q, limit=limit, doc_type=docType)
    return {"query": q, "count": len(hits), "items": hits}


@router.get("/api/project-docs/{doc_id}")
def get_project_doc(doc_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM project_docs WHERE id=? AND project_id=?",
            (doc_id, auth.project_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "项目文档不存在")
    return _doc_wire(row, include_content=True)


@router.post("/api/project-docs")
def create_project_doc(body: ProjectDocPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    try:
        with rt.db() as connection:
            doc, deduplicated = upsert_project_doc(
                connection,
                project_id=auth.project_id,
                title=body.title,
                content_text=body.content,
                doc_type=body.docType,
                source_name=body.sourceName or "手动粘贴",
                created_by=auth.user_id,
            )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {**doc, "deduplicated": deduplicated}


@router.post("/api/project-docs/upload")
async def upload_project_doc(
    file: UploadFile = File(...),
    title: str = Form(""),
    docType: str = Form("prd"),
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    filename = (file.filename or "project-doc.md").strip()
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"暂不支持 {ext} 文件，请上传 Markdown / TXT / JSON / YAML / CSV 文本")
    raw = await file.read(MAX_PROJECT_DOC_BYTES + 1)
    if len(raw) > MAX_PROJECT_DOC_BYTES:
        raise HTTPException(400, "单个项目文档不能超过 512 KB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "请上传 UTF-8 编码的文本文档") from None
    effective_title = title.strip() or filename.rsplit(".", 1)[0]
    try:
        with rt.db() as connection:
            doc, deduplicated = upsert_project_doc(
                connection,
                project_id=auth.project_id,
                title=effective_title,
                content_text=text,
                doc_type=docType,
                source_name=filename,
                created_by=auth.user_id,
            )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {**doc, "deduplicated": deduplicated}


@router.delete("/api/project-docs/{doc_id}")
def delete_project_doc(doc_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT id FROM project_docs WHERE id=? AND project_id=?",
            (doc_id, auth.project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "项目文档不存在")
        delete_doc_chunks(connection, doc_id)
        connection.execute("DELETE FROM project_docs WHERE id=? AND project_id=?", (doc_id, auth.project_id))
    return {"deleted": doc_id}

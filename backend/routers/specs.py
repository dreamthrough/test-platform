"""Specs, overview, health, and interactive endpoint catalog routes."""
from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlparse

import httpx
import requests
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project
from ..environment_login import (
    ACCOUNT_VARIABLE, PASSWORD_VARIABLE, TOKEN_VARIABLE, LoginError, bearer_token,
    direct_test_session, is_login_route, login_variables, needs_environment_token,
    response_access_token,
)
from ..pytest_harness.diagnostics import MissingFieldsError
from ..pytest_harness.test_generated import redact_text, request_step, safe_preview
from ..pytest_harness.variables import VariableError, resolve_auth, resolve_case
from ..services.execution import login_endpoint_for_run, request_contract
from ..services.openapi import (
    MAX_SPEC_BYTES, SwaggerPage, UrlImport, analyze_spec_auth_requirements, canonical_json, decode_endpoint, deduplicate_endpoints,
    document_url, infer_document_format, is_html_document, parse_document, persist_endpoints,
    positive_status, read_online_document, resolve_schema, security_schemes_from_document, source_media_type,
)
from ..services.secrets import describe_environment_secrets, resolve_runtime_secrets
from ..services.spec_diff import record_spec_diff, spec_diff_wire

ENVIRONMENT_BEARER_VARIABLES = ("access_token", "bearer_token", "token")
router = APIRouter()


@router.get("/api/health")
def health():
    return {"status": "ok"}


@router.get("/api/overview")
def overview(auth: AuthContext = require_project("viewer", token_scope="read")):
    pid = auth.project_id
    with rt.db() as connection:
        return {
            "endpointCount": connection.execute("SELECT COUNT(*) FROM endpoints WHERE project_id=?", (pid,)).fetchone()[0],
            "caseCount": connection.execute("SELECT COUNT(*) FROM cases WHERE project_id=?", (pid,)).fetchone()[0],
            "runCount": connection.execute("SELECT COUNT(*) FROM runs WHERE project_id=?", (pid,)).fetchone()[0],
            "failCount": connection.execute("SELECT COALESCE(SUM(fail_count),0) FROM runs WHERE project_id=?", (pid,)).fetchone()[0],
            "specCount": connection.execute("SELECT COUNT(*) FROM specs WHERE project_id=?", (pid,)).fetchone()[0],
        }


@router.get("/api/specs")
def list_specs(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            """SELECT s.*, COUNT(DISTINCT se.endpoint_id) endpoint_count
            FROM specs s LEFT JOIN spec_endpoints se ON se.spec_id=s.id
            WHERE s.project_id=?
            GROUP BY s.id ORDER BY s.id DESC""",
            (auth.project_id,),
        ).fetchall()
    items = []
    for row in rows:
        source = urlparse(row["source_url"] or "")
        items.append({"id": row["id"], "title": row["title"], "sourceLabel": row["source_label"],
                      "sourceLocation": f"{source.hostname}{source.path}" if source.hostname else None,
                      "endpointCount": row["endpoint_count"], "importedAt": row["imported_at"]})
    return {"items": items}


def _project_name(connection, project_id: str) -> str:
    row = connection.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
    return str(row["name"]) if row and row["name"] else ("默认项目" if project_id == "default" else project_id)


def _fetch_online_spec(url_str: str) -> tuple[bytes, Any, Any, str]:
    url = document_url(url_str.strip())
    with rt.httpx.Client(timeout=12, headers={"Accept": "application/json, application/yaml, text/yaml, text/html, */*"}) as client:
        raw, page_url, content_type = read_online_document(client, url)
        source_url = page_url
        if is_html_document(raw, content_type):
            page = SwaggerPage()
            page.feed(raw.decode("utf-8", errors="replace"))
            page.close()
            if not page.spec_url:
                raise ValueError("此页面没有可识别的 Swagger UI 定义地址，请直接输入 OpenAPI JSON/YAML 地址")
            spec_url = document_url(str(page_url.join(page.spec_url)))
            raw, source_url, content_type = read_online_document(client, spec_url, same_origin_as=page_url)
            if is_html_document(raw, content_type):
                raise ValueError("Swagger UI 的定义地址返回了网页，请检查访问权限或直接输入 OpenAPI JSON/YAML 地址")
    return raw, page_url, source_url, content_type


def preview_spec(
    document: dict[str, Any],
    source_label: str,
    source_type: str,
    *,
    project_id: str = "default",
    raw_document: bytes | None = None,
    source_url: str | None = None,
    source_format: str | None = None,
) -> dict[str, Any]:
    info = document.get("info") if isinstance(document.get("info"), dict) else {}
    title = str(info.get("title") or "未命名接口文档").strip()
    version = str(info.get("version") or "").strip()
    description = str(info.get("description") or "").strip()
    raw_json = json.dumps(document, ensure_ascii=False, sort_keys=True)
    if raw_document is None:
        raw_document = raw_json.encode("utf-8")
    source_format = source_format or infer_document_format(raw_document)
    fingerprint = canonical_json(document)

    base_path = document.get("basePath", "") if document.get("swagger") else ""
    parsed_ops: list[dict[str, Any]] = []
    for path, original_path_item in (document.get("paths") or {}).items():
        if not isinstance(original_path_item, dict):
            continue
        path_item = resolve_schema(original_path_item, document)
        for method, operation in path_item.items():
            method_lower = method.lower()
            if method_lower not in {"get", "post", "put", "patch", "delete", "head", "options"} or not isinstance(operation, dict):
                continue
            full_path = f"{base_path.rstrip('/')}{path}" if base_path else path
            parsed_ops.append({
                "method": method_lower.upper(),
                "path": full_path,
                "summary": str(operation.get("summary") or "").strip(),
                "description": str(operation.get("description") or path_item.get("description") or "").strip(),
                "deprecated": bool(operation.get("deprecated", False)),
                "hasRequestBody": bool(operation.get("requestBody")),
                "responseCount": len(operation.get("responses") or {}),
            })
    if not parsed_ops:
        raise ValueError("文档中没有可识别的 HTTP 操作")

    with rt.db() as connection:
        project_name = _project_name(connection, project_id)
        existing_specs = connection.execute(
            "SELECT id, title, source_type, raw_json FROM specs WHERE project_id=? ORDER BY id DESC",
            (project_id,),
        ).fetchall()
        identical_spec_exists = False
        same_title_spec_exists = False
        spec_meta_by_id: dict[int, tuple[str, str]] = {}
        for row in existing_specs:
            spec_meta_by_id[row["id"]] = (row["title"], row["source_type"])
            if row["title"] == title:
                same_title_spec_exists = True
            try:
                if canonical_json(json.loads(row["raw_json"])) == fingerprint:
                    identical_spec_exists = True
            except (TypeError, ValueError):
                pass

        existing_eps = connection.execute(
            "SELECT id, spec_id, method, path, summary FROM endpoints WHERE project_id=?",
            (project_id,),
        ).fetchall()
        active_env_row = connection.execute(
            "SELECT id, name, auth_type, variables_json FROM environments WHERE project_id=? AND is_active=1 LIMIT 1",
            (project_id,),
        ).fetchone()
        active_env_info = None
        secret_vars: set[str] = set()
        auth_keys: set[str] = set()
        if active_env_row:
            sec_desc = describe_environment_secrets(connection, active_env_row["id"])
            secret_vars = set(sec_desc["configuredSecretVariables"])
            auth_keys = set(sec_desc["configuredAuthKeys"])
            active_env_info = {
                "id": active_env_row["id"],
                "name": active_env_row["name"],
                "authType": active_env_row["auth_type"],
                "variables": json.loads(active_env_row["variables_json"] or "[]"),
            }

    auth_requirements = analyze_spec_auth_requirements(
        document,
        active_env=active_env_info,
        configured_secret_vars=secret_vars,
        configured_auth_keys=auth_keys,
    )

    by_route: dict[tuple[str, str], list[Any]] = {}
    for row in existing_eps:
        by_route.setdefault((row["method"], row["path"]), []).append(row)

    new_count = 0
    identical_count = 0
    updated_count = 0
    sample_overlap_count = 0
    preview_items: list[dict[str, Any]] = []
    for op in parsed_ops:
        route_key = (op["method"], op["path"])
        matches = by_route.get(route_key) or []
        if not matches:
            new_count += 1
            status = "new"
            existing_title = None
        else:
            real_matches = [m for m in matches if spec_meta_by_id.get(m["spec_id"], ("", ""))[1] != "sample"]
            if not real_matches:
                sample_overlap_count += 1
                new_count += 1
                status = "new"
                existing_title = spec_meta_by_id.get(matches[0]["spec_id"], ("示例文档", "sample"))[0]
            elif identical_spec_exists:
                identical_count += 1
                status = "identical"
                existing_title = spec_meta_by_id.get(real_matches[0]["spec_id"], ("", ""))[0]
            else:
                same_summary = any(m["summary"] == op["summary"] for m in real_matches)
                if same_summary and not same_title_spec_exists:
                    identical_count += 1
                    status = "identical"
                else:
                    updated_count += 1
                    status = "updated"
                existing_title = spec_meta_by_id.get(real_matches[0]["spec_id"], ("", ""))[0]
        preview_items.append({
            "method": op["method"],
            "path": op["path"],
            "summary": op["summary"] or op["path"],
            "status": status,
            "deprecated": op["deprecated"],
            "hasDescription": bool(op["description"]),
            "existingSpecTitle": existing_title,
        })

    # Prioritize showing updated and new items first in the confirmation list.
    priority_order = {"updated": 0, "new": 1, "identical": 2}
    preview_items.sort(key=lambda item: (priority_order.get(item["status"], 9), item["path"], item["method"]))

    return {
        "projectId": project_id,
        "projectName": project_name,
        "title": title,
        "version": version,
        "description": description[:300],
        "sourceLabel": source_label,
        "sourceType": source_type,
        "sourceUrl": source_url,
        "sourceFormat": source_format,
        "endpointCount": len(parsed_ops),
        "identicalSpecExists": identical_spec_exists,
        "sameTitleSpecExists": same_title_spec_exists,
        "newCount": new_count,
        "identicalCount": identical_count,
        "updatedCount": updated_count,
        "sampleOverlapCount": sample_overlap_count,
        "authRequirements": auth_requirements,
        "endpoints": preview_items[:12],
    }


def _sync_env_auth_prerequisites(connection, project_id: str, document: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    active_env_row = connection.execute(
        "SELECT id, name, auth_type, variables_json FROM environments WHERE project_id=? AND is_active=1 LIMIT 1",
        (project_id,),
    ).fetchone()
    active_env_info = None
    secret_vars: set[str] = set()
    auth_keys: set[str] = set()
    if active_env_row:
        sec_desc = describe_environment_secrets(connection, active_env_row["id"])
        secret_vars = set(sec_desc["configuredSecretVariables"])
        auth_keys = set(sec_desc["configuredAuthKeys"])
        active_env_info = {
            "id": active_env_row["id"],
            "name": active_env_row["name"],
            "authType": active_env_row["auth_type"],
            "variables": json.loads(active_env_row["variables_json"] or "[]"),
        }

    auth_req = analyze_spec_auth_requirements(
        document,
        active_env=active_env_info,
        configured_secret_vars=secret_vars,
        configured_auth_keys=auth_keys,
    )
    if not active_env_row or not auth_req["schemes"]:
        return auth_req, None

    current_vars = list(active_env_info["variables"]) if active_env_info else []
    existing_lower = {str(v.get("name") or "").lower() for v in current_vars if isinstance(v, dict)}
    added_vars: list[str] = []
    for item in auth_req["missingVariables"]:
        if item.get("authField"):
            continue
        name = str(item["name"]).strip()
        if not name or name.lower() in existing_lower:
            continue
        entry: dict[str, Any] = {"name": name, "secret": bool(item.get("secret", True))}
        if not entry["secret"]:
            entry["value"] = ""
        current_vars.append(entry)
        existing_lower.add(name.lower())
        added_vars.append(name)

    updated_auth_type: str | None = None
    recommended = auth_req["recommendedAuthType"]
    if auth_req["authTypeMismatch"] and recommended != "none":
        updated_auth_type = recommended

    if added_vars or updated_auth_type:
        connection.execute(
            "UPDATE environments SET auth_type=?, variables_json=?, updated_at=? WHERE id=? AND project_id=?",
            (
                updated_auth_type or active_env_row["auth_type"],
                json.dumps(current_vars, ensure_ascii=False),
                rt.now(),
                active_env_row["id"],
                project_id,
            ),
        )
        return auth_req, {
            "environmentId": active_env_row["id"],
            "environmentName": active_env_row["name"],
            "addedVariables": added_vars,
            "updatedAuthType": updated_auth_type,
        }
    return auth_req, None


def store_spec(
    document: dict[str, Any],
    source_label: str,
    source_type: str,
    *,
    project_id: str = "default",
    raw_document: bytes | None = None,
    source_url: str | None = None,
    source_format: str | None = None,
    sync_env_auth: bool = True,
):
    title = ((document.get("info") or {}).get("title") or "未命名接口文档").strip()
    raw_json = json.dumps(document, ensure_ascii=False, sort_keys=True)
    if raw_document is None:
        raw_document = raw_json.encode("utf-8")
    source_format = source_format or infer_document_format(raw_document)
    content_sha256 = hashlib.sha256(raw_document).hexdigest()
    fingerprint = canonical_json(document)
    with rt.db() as connection:
        project_name = _project_name(connection, project_id)
        previous_row = connection.execute(
            "SELECT id, raw_json FROM specs WHERE project_id=? AND title=? ORDER BY id DESC LIMIT 1",
            (project_id, title),
        ).fetchone()
        previous_doc = None
        previous_spec_id = None
        if previous_row:
            previous_spec_id = previous_row["id"]
            try:
                previous_doc = json.loads(previous_row["raw_json"])
            except (TypeError, ValueError):
                previous_doc = None
        # Deduplicate identical spec documents across the entire project regardless of upload method/filename.
        candidates = connection.execute(
            "SELECT id, raw_json FROM specs WHERE project_id=? AND (title=? OR content_sha256=?) ORDER BY id DESC",
            (project_id, title, content_sha256),
        ).fetchall()
        matching_ids = []
        for row in candidates:
            try:
                if canonical_json(json.loads(row["raw_json"])) == fingerprint:
                    matching_ids.append(row["id"])
            except (TypeError, ValueError):
                continue
        existing_id = matching_ids[0] if matching_ids else None
        deduplicated_spec = existing_id is not None
        if existing_id is None:
            existing_id = connection.execute(
                """INSERT INTO specs
                (project_id,title,source_label,source_type,imported_at,raw_json,source_format,source_url,raw_document,content_sha256,content_size)
                VALUES(?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (project_id, title, source_label, source_type, rt.now(), raw_json, source_format, source_url, raw_document,
                 content_sha256, len(raw_document)),
            ).fetchone()[0]
        else:
            connection.execute(
                """UPDATE specs SET imported_at=?,source_label=?,source_type=?,raw_json=?,source_format=?,source_url=?,
                raw_document=?,content_sha256=?,content_size=? WHERE id=? AND project_id=?""",
                (rt.now(), source_label, source_type, raw_json, source_format, source_url, raw_document,
                 content_sha256, len(raw_document), existing_id, project_id),
            )
            # Clean up any legacy duplicate specs with the exact same fingerprint in this project.
            for extra_id in matching_ids[1:]:
                connection.execute(
                    "UPDATE endpoints SET spec_id=? WHERE project_id=? AND spec_id=?",
                    (existing_id, project_id, extra_id),
                )
                for link in connection.execute("SELECT endpoint_id FROM spec_endpoints WHERE spec_id=?", (extra_id,)).fetchall():
                    connection.execute(
                        "INSERT INTO spec_endpoints(spec_id,endpoint_id) VALUES(?,?) ON CONFLICT (spec_id, endpoint_id) DO NOTHING",
                        (existing_id, link["endpoint_id"]),
                    )
                connection.execute("DELETE FROM spec_endpoints WHERE spec_id=?", (extra_id,))
                connection.execute("DELETE FROM specs WHERE id=? AND project_id=?", (extra_id, project_id))
        count = persist_endpoints(connection, existing_id, document, project_id=project_id)
        merged_count = deduplicate_endpoints(connection, project_id=project_id)
        diff_summary = record_spec_diff(
            connection,
            project_id=project_id,
            spec_id=existing_id,
            previous_spec_id=previous_spec_id if previous_spec_id != existing_id else None,
            title=title,
            source_label=source_label,
            old_doc=previous_doc if previous_spec_id != existing_id else None,
            new_doc=document,
        )
        auth_req, env_sync = (
            _sync_env_auth_prerequisites(connection, project_id, document)
            if sync_env_auth
            else (None, None)
        )
    response: dict[str, Any] = {
        "title": title,
        "endpointCount": count,
    }
    if deduplicated_spec:
        response["deduplicated"] = True
    if merged_count > 0:
        response["mergedEndpointCount"] = merged_count
    if diff_summary:
        response["diffSummary"] = {
            "id": diff_summary["id"],
            "addedCount": diff_summary["addedCount"],
            "removedCount": diff_summary["removedCount"],
            "changedCount": diff_summary["changedCount"],
            "breakingCount": diff_summary["breakingCount"],
            "impactedCaseCount": diff_summary["impactedCaseCount"],
        }
    if auth_req and auth_req["schemes"]:
        response["authRequirements"] = auth_req
    if env_sync:
        response["envSync"] = env_sync
    return response


@router.get("/api/specs/diffs")
def list_spec_diffs(limit: int = 30, auth: AuthContext = require_project("viewer", token_scope="read")):
    capped = max(1, min(100, limit))
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM spec_diffs WHERE project_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (auth.project_id, capped),
        ).fetchall()
    return {"items": [spec_diff_wire(row) for row in rows]}


@router.get("/api/specs/diffs/{diff_id}")
def get_spec_diff(diff_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM spec_diffs WHERE id=? AND project_id=?",
            (diff_id, auth.project_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "变更记录不存在")
    return spec_diff_wire(row, include_detail=True)


@router.get("/api/specs/{spec_id}/document")
def get_spec_document(spec_id: int, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            """SELECT id,title,source_label,source_type,source_url,source_format,imported_at,
            content_sha256,content_size,raw_json FROM specs WHERE id=? AND project_id=?""",
            (spec_id, auth.project_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "接口文档不存在")
    return {
        "id": row["id"],
        "title": row["title"],
        "sourceLabel": row["source_label"],
        "sourceType": row["source_type"],
        "sourceUrl": row["source_url"],
        "sourceFormat": row["source_format"],
        "importedAt": row["imported_at"],
        "contentHash": row["content_sha256"],
        "contentSize": row["content_size"],
        "document": json.loads(row["raw_json"]),
    }


@router.get("/api/specs/{spec_id}/source")
def get_spec_source(spec_id: int, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT title,source_format,raw_document,raw_json,content_sha256 FROM specs WHERE id=? AND project_id=?",
            (spec_id, auth.project_id),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "接口文档不存在")
    raw_document = bytes(row["raw_document"]) if row["raw_document"] is not None else row["raw_json"].encode("utf-8")
    source_format = row["source_format"] or infer_document_format(raw_document)
    return Response(
        content=raw_document,
        media_type=source_media_type(source_format),
        headers={
            "Content-Disposition": f'attachment; filename="spec-{spec_id}.{source_format}"',
            "X-Content-SHA256": row["content_sha256"] or hashlib.sha256(raw_document).hexdigest(),
        },
    )


@router.post("/api/specs/preview-file")
async def preview_spec_file(file: UploadFile = File(...), auth: AuthContext = require_project("qa", token_scope="write")):
    try:
        raw = await file.read(MAX_SPEC_BYTES + 1)
        document = parse_document(raw, file.filename or "openapi.json")
        return preview_spec(
            document,
            file.filename or "本地文件",
            "file",
            project_id=auth.project_id,
            raw_document=raw,
            source_format=infer_document_format(raw, file.filename or "", file.content_type or ""),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        raise HTTPException(400, f"无法解析接口文档：{error}") from error


@router.post("/api/specs/preview-url")
def preview_spec_url(body: UrlImport, auth: AuthContext = require_project("qa", token_scope="write")):
    try:
        raw, page_url, source_url, content_type = _fetch_online_spec(body.url)
        document = parse_document(raw)
        return preview_spec(
            document,
            f"在线文档 · {page_url.netloc.decode('ascii')}",
            "url",
            project_id=auth.project_id,
            raw_document=raw,
            source_url=str(source_url),
            source_format=infer_document_format(raw, content_type=content_type),
        )
    except (httpx.HTTPStatusError, httpx.RequestError, httpx.InvalidURL) as error:
        if isinstance(error, httpx.HTTPStatusError):
            detail = f"服务器返回 HTTP {error.response.status_code}，请检查文档地址与访问权限"
        elif isinstance(error, httpx.TimeoutException):
            detail = "请求超时，请检查接口文档是否可访问"
        else:
            detail = "无法访问接口文档，请检查地址与网络连接"
        raise HTTPException(400, f"在线文档读取失败：{detail}") from error
    except ValueError as error:
        raise HTTPException(400, f"在线文档读取失败：{error}") from error


@router.post("/api/specs/import-file")
async def import_spec_file(
    file: UploadFile = File(...),
    syncEnvAuth: bool = Form(True),
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    try:
        raw = await file.read(MAX_SPEC_BYTES + 1)
        document = parse_document(raw, file.filename or "openapi.json")
        return store_spec(
            document,
            file.filename or "本地文件",
            "file",
            project_id=auth.project_id,
            raw_document=raw,
            source_format=infer_document_format(raw, file.filename or "", file.content_type or ""),
            sync_env_auth=syncEnvAuth,
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        raise HTTPException(400, f"无法导入接口文档：{error}") from error


@router.post("/api/specs/import-url")
def import_spec_url(body: UrlImport, auth: AuthContext = require_project("qa", token_scope="write")):
    try:
        raw, page_url, source_url, content_type = _fetch_online_spec(body.url)
        document = parse_document(raw)
        return store_spec(
            document,
            f"在线文档 · {page_url.netloc.decode('ascii')}",
            "url",
            project_id=auth.project_id,
            raw_document=raw,
            source_url=str(source_url),
            source_format=infer_document_format(raw, content_type=content_type),
            sync_env_auth=body.syncEnvAuth,
        )
    except (httpx.HTTPStatusError, httpx.RequestError, httpx.InvalidURL) as error:
        if isinstance(error, httpx.HTTPStatusError):
            detail = f"服务器返回 HTTP {error.response.status_code}，请检查文档地址与访问权限"
        elif isinstance(error, httpx.TimeoutException):
            detail = "请求超时，请检查接口文档是否可访问"
        else:
            detail = "无法访问接口文档，请检查地址与网络连接"
        raise HTTPException(400, f"在线文档读取失败：{detail}") from error
    except ValueError as error:
        raise HTTPException(400, f"在线文档读取失败：{error}") from error


@router.get("/api/endpoints")
def list_endpoints(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM endpoints WHERE project_id=? ORDER BY spec_id DESC, method, path",
            (auth.project_id,),
        ).fetchall()
        links_by_endpoint: dict[str, list[int]] = {}
        if rows:
            endpoint_ids = [row["id"] for row in rows]
            placeholders = ",".join("?" for _ in endpoint_ids)
            for link in connection.execute(
                f"SELECT endpoint_id, spec_id FROM spec_endpoints WHERE endpoint_id IN ({placeholders})",
                endpoint_ids,
            ).fetchall():
                links_by_endpoint.setdefault(link["endpoint_id"], []).append(link["spec_id"])
        spec_ids = sorted({
            sid
            for row in rows
            for sid in (links_by_endpoint.get(row["id"]) or [row["spec_id"]])
        })
        schemes_by_spec: dict[int, dict[str, Any]] = {}
        imported_by_spec: dict[int, str] = {}
        if spec_ids:
            placeholders = ",".join("?" for _ in spec_ids)
            for spec_row in connection.execute(
                f"SELECT id, imported_at, raw_json FROM specs WHERE id IN ({placeholders})", spec_ids
            ).fetchall():
                imported_by_spec[spec_row["id"]] = spec_row["imported_at"]
                try:
                    document = json.loads(spec_row["raw_json"])
                except (TypeError, ValueError):
                    document = {}
                schemes_by_spec[spec_row["id"]] = security_schemes_from_document(document)
    items = []
    for row in rows:
        row_spec_ids = sorted(set(links_by_endpoint.get(row["id"]) or [row["spec_id"]]))
        updated_at = max((imported_by_spec.get(sid, "") for sid in row_spec_ids), default="") or None
        schemes: dict[str, Any] = {}
        for spec_id in row_spec_ids:
            schemes.update(schemes_by_spec.get(spec_id, {}))
        items.append({**decode_endpoint(row, schemes), "updatedAt": updated_at, "specIds": row_spec_ids})
    items.sort(key=lambda item: (item["updatedAt"] or "", max(item["specIds"]) if item["specIds"] else 0), reverse=True)
    return {"items": items}


class EndpointTryRequest(BaseModel):
    endpointId: str
    environmentId: str | None = None
    pathValues: dict[str, Any] = Field(default_factory=dict)
    query: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    cookies: dict[str, Any] = Field(default_factory=dict)
    requestBody: Any = None
    auth: dict[str, Any] = Field(default_factory=dict)
    secretVariables: dict[str, str] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)


def endpoint_requires_bearer(connection, endpoint):
    security = json.loads(endpoint["security_json"])
    if not security or endpoint["spec_id"] is None:
        return False
    spec = connection.execute("SELECT raw_json FROM specs WHERE id=?", (endpoint["spec_id"],)).fetchone()
    if not spec:
        return False
    schemes = (json.loads(spec["raw_json"]).get("components") or {}).get("securitySchemes") or {}
    return any(str((schemes.get(name) or {}).get("scheme", "")).lower() == "bearer"
               or (name not in schemes and "bearer" in name.lower()) for name in security)


def cache_interactive_token(environment_id, token):
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        environment = connection.execute("SELECT variables_json FROM environments WHERE id=?", (environment_id,)).fetchone()
        if not environment:
            return
        definitions = [item for item in json.loads(environment["variables_json"]) if item["name"] != TOKEN_VARIABLE]
        definitions.append({"name": TOKEN_VARIABLE, "secret": True})
        connection.execute("UPDATE environments SET variables_json=?, updated_at=? WHERE id=?",
                           (json.dumps(definitions, ensure_ascii=False), rt.now(), environment_id))


@router.post("/api/endpoints/try")
def try_endpoint(body: EndpointTryRequest, auth: AuthContext = require_project("dev", token_scope="run")):
    endpoint_id = body.endpointId
    if len(json.dumps(body.model_dump(), ensure_ascii=False).encode()) > 1024 * 1024:
        raise HTTPException(400, "调试请求内容不能超过 1 MB")
    with rt.db() as connection:
        endpoint_row = connection.execute(
            "SELECT * FROM endpoints WHERE id=? AND project_id=?", (endpoint_id, auth.project_id)
        ).fetchone()
        if not endpoint_row:
            raise HTTPException(404, "接口不存在")
        if body.environmentId is not None:
            environment = connection.execute(
                "SELECT * FROM environments WHERE id=? AND project_id=?", (body.environmentId, auth.project_id)
            ).fetchone()
            if not environment:
                raise HTTPException(404, "所选运行环境不存在")
        else:
            environment = connection.execute(
                "SELECT * FROM environments WHERE project_id=? AND is_active=1", (auth.project_id,)
            ).fetchone()
            if not environment:
                raise HTTPException(400, "请先激活或指定一个环境")
        if not environment["base_url"]:
            raise HTTPException(400, "请先为目标环境配置 Base URL")
        spec_row = connection.execute("SELECT raw_json FROM specs WHERE id=?", (endpoint_row["spec_id"],)).fetchone() if endpoint_row["spec_id"] is not None else None
        spec_schemes = security_schemes_from_document(json.loads(spec_row["raw_json"])) if spec_row else {}
        endpoint = decode_endpoint(endpoint_row, spec_schemes)
        requires_bearer = endpoint_requires_bearer(connection, endpoint_row)
        merged_auth, merged_secrets, merged_settings = resolve_runtime_secrets(
            connection,
            environment["id"],
            request_auth=body.auth,
            request_secret_variables=body.secretVariables,
            request_settings=body.settings,
        )

    try:
        timeout_seconds = min(60, max(1, int(merged_settings.get("timeoutSec", 10))))
    except (TypeError, ValueError):
        timeout_seconds = 10
    variables = {}
    secret_names = []
    for variable in json.loads(environment["variables_json"]):
        name = variable["name"]
        if variable["secret"]:
            value = merged_secrets.get(name, "")
            if value.strip():
                variables[name] = value
                secret_names.append(name)
        else:
            variables[name] = variable.get("value", "")

    path_values = dict(body.pathValues)
    query_values = dict(body.query)
    header_values = {key: value for key, value in body.headers.items() if not isinstance(value, str) or value.strip()}
    cookie_values_by_name = {
        name: value for name, value in body.cookies.items() if not isinstance(value, str) or value.strip()
    }
    for location, values in (
        ("path", path_values),
        ("query", query_values),
        ("header", header_values),
        ("cookie", cookie_values_by_name),
    ):
        for parameter in endpoint["params"]:
            name = parameter.get("name")
            current = values.get(name)
            if parameter.get("in") == location and name in variables and (
                current is None or isinstance(current, str) and not current.strip()
            ):
                values[name] = "${" + name + "}"
    # Auto-bind apiKey security schemes (e.g. DevKey -> X-Test-Key) from matching env variables such as x_test_key
    var_by_lower = {k.lower(): k for k in variables}
    location_buckets = {"header": header_values, "query": query_values, "cookie": cookie_values_by_name}
    for scheme in endpoint.get("authSchemes") or []:
        if scheme.get("type") != "apiKey" or not scheme.get("paramName"):
            continue
        loc = str(scheme.get("in") or "").lower()
        param_name = str(scheme["paramName"]).strip()
        bucket = location_buckets.get(loc)
        if bucket is None:
            continue
        already_set = any(
            k.lower() == param_name.lower() and (not isinstance(v, str) or v.strip())
            for k, v in bucket.items()
        )
        if already_set:
            continue
        import re as _re
        canon = _re.sub(r"[^a-zA-Z0-9]+", "_", param_name).strip("_").lower()
        scheme_alias = _re.sub(r"[^a-zA-Z0-9]+", "_", str(scheme.get("name") or "")).strip("_").lower()
        candidates = [param_name.lower(), canon, scheme_alias]
        if canon.startswith("x_"):
            candidates.append(canon[2:])
        matched_var = next((var_by_lower[c] for c in candidates if c in var_by_lower), None)
        if matched_var:
            bucket[param_name] = "${" + matched_var + "}"
    cookie_values = [f"{name}={value}" for name, value in cookie_values_by_name.items()]
    if cookie_values:
        existing = next((value for key, value in header_values.items() if key.lower() == "cookie" and isinstance(value, str)), "")
        header_values = {key: value for key, value in header_values.items() if key.lower() != "cookie"}
        header_values["Cookie"] = "; ".join(filter(None, [existing, *cookie_values]))
    step = {
        "name": endpoint["summary"] or endpoint["path"], "method": endpoint["method"], "path": endpoint["path"],
        "pathValues": path_values, "query": query_values, "headers": header_values,
        "body": body.requestBody, "expectedStatus": positive_status(endpoint),
        "requestContract": request_contract(endpoint["params"], endpoint["body"]),
    }
    if not endpoint["security"] and is_login_route(endpoint["method"], endpoint["path"]):
        step["loginEndpoint"] = True

    auth = {**merged_auth, "mode": environment["auth_type"]}
    auth_notice = None
    explicit_auth_header = next(
        (value for key, value in header_values.items() if key.lower() == "authorization" and isinstance(value, str) and value.strip()),
        "",
    )
    token = None
    try:
        resolved_auth = resolve_auth(auth, variables)
        token = bearer_token(resolved_auth.get("token"))
    except VariableError:
        resolved_auth = auth
    if not token:
        token = next((
            candidate for name in ENVIRONMENT_BEARER_VARIABLES
            if (candidate := bearer_token(variables.get(name)))
        ), None)
    if requires_bearer and not token and not explicit_auth_header and not step.get("loginEndpoint"):
        credentials = login_variables(variables)
        if all(credentials):
            try:
                with rt.db() as connection:
                    login_path, login_schema = login_endpoint_for_run(
                        connection, [{"authSpecId": endpoint_row["spec_id"], "path": endpoint["path"]}]
                    )
                token = rt.login_for_token(environment["base_url"], login_path, login_schema, credentials, timeout_seconds)
                variables[TOKEN_VARIABLE] = token
                if TOKEN_VARIABLE not in secret_names:
                    secret_names.append(TOKEN_VARIABLE)
            except (HTTPException, LoginError) as error:
                auth_notice = f"自动登录未完成：{error.detail if isinstance(error, HTTPException) else error}。已发送未认证请求。"
        else:
            auth_notice = "当前环境没有可用的 access_token 或登录凭据，已发送未认证请求。"

    started_auth = None if explicit_auth_header else (token or resolved_auth.get("token"))
    if explicit_auth_header:
        request_auth, bearer = {}, None
    elif requires_bearer and started_auth:
        request_auth, bearer = {}, started_auth
    else:
        request_auth, bearer = rt.flow_step_auth(step, auth, variables, started_auth)
    try:
        resolved_step = resolve_case(step, variables)
        with direct_test_session() as session:
            response, duration, path, request_secrets, _ = request_step(
                resolved_step, session, environment["base_url"], request_auth,
                [variables[name] for name in secret_names], flow_token=bearer,
            )
    except MissingFieldsError as error:
        raise HTTPException(422, {"code": "missing_required_fields", "message": str(error), "fields": error.fields}) from None
    except VariableError as error:
        raise HTTPException(422, str(error)) from None
    except requests.RequestException as error:
        raise HTTPException(502, f"{type(error).__name__}: 请求未能完成，请检查目标服务状态与网络连接") from None

    returned_token = response_access_token(response)
    token_update = None
    if returned_token and (requires_bearer or step.get("loginEndpoint")):
        cache_interactive_token(environment["id"], returned_token)
        token_update = {"environmentId": environment["id"], "accessToken": returned_token}
        request_secrets = [*request_secrets, returned_token]
    try:
        response_body = safe_preview(response.json(), request_secrets, truncate=False)
        response_text = json.dumps(response_body, ensure_ascii=False, allow_nan=False)
        response_kind = "json"
    except ValueError:
        response_body = response_text = redact_text(response.text, request_secrets)
        response_kind = "text"
    body_truncated = len(response_text.encode("utf-8")) > rt.MAX_INTERACTIVE_RESPONSE_BYTES
    if body_truncated:
        response_body = response_text[:20000]
        response_kind = "text"
    payload = {
        "status": response.status_code, "statusText": response.reason or "", "expectedStatus": step["expectedStatus"],
        "durationMs": duration, "url": redact_text(environment["base_url"].rstrip("/") + "/" + path.lstrip("/"), request_secrets),
        "contentType": response.headers.get("content-type", ""), "body": response_body, "bodyType": response_kind,
        "headers": safe_preview(dict(response.headers), request_secrets),
    }
    if body_truncated:
        payload["bodyTruncated"] = True
    if auth_notice:
        payload["authNotice"] = auth_notice
    if token_update:
        payload["environmentVariableUpdate"] = token_update
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})

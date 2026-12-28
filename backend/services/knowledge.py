"""Lightweight heading-aware chunking & hybrid keyword retrieval for project knowledge docs."""
from __future__ import annotations

import math
import re
import uuid
from typing import Any

from ..runtime import rt

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_./:-]+|[\u4e00-\u9fff]{1,2}")


def chunk_markdown(text: str, *, max_chars: int = 800, overlap: int = 80) -> list[dict[str, str]]:
    """Split a Markdown/text document into heading-aware chunks within `max_chars`."""
    raw = (text or "").strip()
    if not raw:
        return []

    sections: list[tuple[str, list[str]]] = []
    heading = ""
    buf: list[str] = []
    for line in raw.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            if buf:
                sections.append((heading, buf))
                buf = []
            heading = m.group(2).strip()[:120]
            continue
        buf.append(line)
    if buf:
        sections.append((heading, buf))

    chunks: list[dict[str, str]] = []
    for sec_heading, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        if len(body) <= max_chars:
            chunks.append({"heading": sec_heading, "content": body})
            continue
        # Pack paragraphs first, falling back to sliding window for huge paragraphs
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        current = ""
        for para in paragraphs:
            if len(para) > max_chars:
                if current:
                    chunks.append({"heading": sec_heading, "content": current.strip()})
                    current = ""
                step = max(120, max_chars - overlap)
                for start in range(0, len(para), step):
                    part = para[start : start + max_chars].strip()
                    if part:
                        chunks.append({"heading": sec_heading, "content": part})
                continue
            candidate = f"{current}\n\n{para}".strip() if current else para
            if len(candidate) <= max_chars:
                current = candidate
            else:
                chunks.append({"heading": sec_heading, "content": current.strip()})
                current = para
        if current:
            chunks.append({"heading": sec_heading, "content": current.strip()})
    return chunks


def replace_doc_chunks(connection, *, doc_id: str, project_id: str, content_text: str) -> int:
    """Re-index chunks for a project doc."""
    chunks = chunk_markdown(content_text)
    connection.execute("DELETE FROM project_doc_chunks WHERE doc_id=?", (doc_id,))
    ts = rt.now()
    for idx, ch in enumerate(chunks):
        connection.execute(
            """INSERT INTO project_doc_chunks
               (id, doc_id, project_id, chunk_index, heading, content_text, char_count, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid.uuid4().hex[:12], doc_id, project_id, idx, ch["heading"], ch["content"], len(ch["content"]), ts),
        )
    return len(chunks)


def delete_doc_chunks(connection, doc_id: str) -> None:
    connection.execute("DELETE FROM project_doc_chunks WHERE doc_id=?", (doc_id,))


def _tokenize(text: str) -> list[str]:
    lowered = (text or "").lower()
    out: list[str] = []
    for tok in _TOKEN_RE.findall(lowered):
        out.append(tok)
        if len(tok) == 2 and all("\u4e00" <= c <= "\u9fff" for c in tok):
            out.append(tok[0])
            out.append(tok[1])
    return out


def search_doc_chunks(
    connection,
    project_id: str,
    query: str,
    *,
    limit: int = 6,
    doc_type: str | None = None,
) -> list[dict[str, Any]]:
    """Rank project doc chunks using BM25-inspired term overlap + exact substring bonus."""
    q = (query or "").strip()
    if not q:
        return []
    q_lower = q.lower()
    q_tokens = set(_tokenize(q))
    if not q_tokens:
        return []

    sql = """SELECT c.id, c.doc_id, c.chunk_index, c.heading, c.content_text,
                    d.title AS doc_title, d.doc_type
             FROM project_doc_chunks c
             JOIN project_docs d ON d.id = c.doc_id
             WHERE c.project_id=?"""
    params: list[Any] = [project_id]
    if doc_type:
        sql += " AND d.doc_type=?"
        params.append(doc_type)

    try:
        rows = connection.execute(sql, tuple(params)).fetchall()
    except Exception:
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    n_docs = max(1, len(rows))
    df: dict[str, int] = {}
    row_tokens: list[tuple[Any, set[str], str]] = []
    for row in rows:
        combined = f"{row['doc_title']} {row['heading']} {row['content_text']}"
        toks = set(_tokenize(combined))
        for t in q_tokens:
            if t in toks:
                df[t] = df.get(t, 0) + 1
        row_tokens.append((row, toks, combined.lower()))

    for row, toks, combined_lower in row_tokens:
        overlap = q_tokens & toks
        if not overlap and q_lower not in combined_lower:
            continue
        score = 0.0
        for t in overlap:
            idf = math.log((n_docs + 1) / (df.get(t, 0) + 0.5)) + 1.0
            score += idf
        if q_lower in combined_lower:
            score += 4.0
        if row["heading"] and q_lower in row["heading"].lower():
            score += 2.0
        if row["doc_title"] and q_lower in row["doc_title"].lower():
            score += 1.5
        scored.append((
            round(score, 3),
            {
                "chunkId": row["id"],
                "docId": row["doc_id"],
                "docTitle": row["doc_title"],
                "docType": row["doc_type"],
                "chunkIndex": row["chunk_index"],
                "heading": row["heading"],
                "snippet": row["content_text"][:420] + ("…" if len(row["content_text"]) > 420 else ""),
                "score": round(score, 3),
            },
        ))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored[: max(1, min(20, limit))]]

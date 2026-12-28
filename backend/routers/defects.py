"""Defect tracking CRUD and one-click conversion from failed test runs."""
from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..agent_tools.registry import redact_tool_output
from ..runtime import rt
from ..security import AuthContext, require_project

router = APIRouter()

Severity = Literal["blocker", "critical", "major", "minor"]
DefectStatus = Literal["open", "confirmed", "in_progress", "resolved", "closed", "wontfix"]


def _defect_wire(row) -> dict[str, Any]:
    try:
        evidence = json.loads(row["evidence_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        evidence = {}
    return {
        "id": row["id"],
        "projectId": row["project_id"],
        "title": row["title"],
        "severity": row["severity"],
        "status": row["status"],
        "runId": row["run_id"],
        "caseId": row["case_id"],
        "caseName": row["case_name"] or "",
        "endpointPath": row["endpoint_path"] or "",
        "method": row["method"] or "",
        "environmentName": row["environment_name"] or "",
        "summary": row["summary"] or "",
        "evidence": evidence,
        "verificationRunId": row["verification_run_id"],
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _find_case_result(results: list[dict[str, Any]], *, case_id: str | None = None, case_name: str | None = None) -> dict[str, Any] | None:
    for item in results:
        if case_id and str(item.get("id") or "") == case_id:
            return item
        if case_name and str(item.get("name") or "") == case_name:
            return item
        for step in item.get("steps") or []:
            if case_id and str(step.get("id") or "") == case_id:
                return step
            if case_name and str(step.get("name") or "") == case_name:
                return step
    return None


class DefectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    severity: Severity = "major"
    runId: str | None = None
    caseId: str | None = None
    caseName: str = ""
    endpointPath: str = ""
    method: str = ""
    environmentName: str = ""
    summary: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)


class DefectFromRunPayload(BaseModel):
    runId: str = Field(min_length=1)
    caseId: str | None = None
    caseName: str = ""
    title: str | None = None
    severity: Severity = "major"
    summary: str = ""


class DefectUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    severity: Severity | None = None
    status: DefectStatus | None = None
    summary: str | None = None
    verificationRunId: str | None = None


def create_defect_record(
    connection,
    *,
    project_id: str,
    title: str,
    severity: str = "major",
    run_id: str | None = None,
    case_id: str | None = None,
    case_name: str = "",
    endpoint_path: str = "",
    method: str = "",
    environment_name: str = "",
    summary: str = "",
    evidence: dict[str, Any] | None = None,
    created_by: str | None = None,
) -> dict[str, Any]:
    defect_id = uuid.uuid4().hex[:12]
    ts = rt.now()
    safe_evidence = redact_tool_output(evidence or {})
    connection.execute(
        """INSERT INTO defects
           (id, project_id, title, severity, status, run_id, case_id, case_name, endpoint_path, method,
            environment_name, summary, evidence_json, verification_run_id, created_by, created_at, updated_at)
           VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
        (
            defect_id, project_id, title.strip()[:200], severity, run_id, case_id,
            case_name[:200], endpoint_path[:240], method[:16], environment_name[:120],
            summary[:4000], json.dumps(safe_evidence, ensure_ascii=False), created_by, ts, ts,
        ),
    )
    row = connection.execute("SELECT * FROM defects WHERE id=?", (defect_id,)).fetchone()
    return _defect_wire(row)


@router.get("/api/defects")
def list_defects(
    status: str | None = None,
    runId: str | None = None,
    severity: str | None = None,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    sql = "SELECT * FROM defects WHERE project_id=?"
    params: list[Any] = [auth.project_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    if runId:
        sql += " AND run_id=?"
        params.append(runId)
    if severity:
        sql += " AND severity=?"
        params.append(severity)
    sql += " ORDER BY created_at DESC, id DESC"
    with rt.db() as connection:
        rows = connection.execute(sql, tuple(params)).fetchall()
    items = [_defect_wire(r) for r in rows]
    by_status: dict[str, int] = {}
    for item in items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    return {"items": items, "summary": {"total": len(items), "byStatus": by_status}}


@router.get("/api/defects/{defect_id}")
def get_defect(defect_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM defects WHERE id=? AND project_id=?",
            (defect_id, auth.project_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "缺陷不存在")
    return _defect_wire(row)


@router.post("/api/defects")
def create_defect(body: DefectCreate, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        return create_defect_record(
            connection,
            project_id=auth.project_id,
            title=body.title,
            severity=body.severity,
            run_id=body.runId,
            case_id=body.caseId,
            case_name=body.caseName,
            endpoint_path=body.endpointPath,
            method=body.method,
            environment_name=body.environmentName,
            summary=body.summary,
            evidence=body.evidence,
            created_by=auth.user_id,
        )


@router.post("/api/defects/from-run")
def create_defect_from_run(body: DefectFromRunPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        run_row = connection.execute(
            "SELECT * FROM runs WHERE id=? AND project_id=?",
            (body.runId, auth.project_id),
        ).fetchone()
        if not run_row:
            raise HTTPException(404, "执行报告不存在")
        try:
            results = json.loads(run_row["results_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            results = []
        matched = _find_case_result(results, case_id=body.caseId, case_name=body.caseName)
        if matched is None and results:
            matched = next((r for r in results if r.get("outcome") in {"failed", "error"}), results[0])

        case_name = body.caseName or (matched.get("name") if matched else "") or run_row["name"]
        method = str((matched or {}).get("method") or "")
        path = str((matched or {}).get("path") or "")
        title = (body.title or f"[接口缺陷] {case_name}").strip()
        summary = body.summary or str((matched or {}).get("message") or (matched or {}).get("responseMessage") or f"来源执行报告 #{body.runId}")
        evidence: dict[str, Any] = {}
        if matched:
            evidence = {
                "expectedStatus": matched.get("expectedStatus"),
                "actualStatus": matched.get("actualStatus"),
                "expectedBusinessCodes": matched.get("expectedBusinessCodes"),
                "actualBusinessCode": matched.get("actualBusinessCode"),
                "failedAssertions": [a for a in (matched.get("assertionResults") or []) if not a.get("passed")],
                "requestDetails": matched.get("requestDetails"),
                "responsePreview": matched.get("responsePreview"),
            }
        return create_defect_record(
            connection,
            project_id=auth.project_id,
            title=title,
            severity=body.severity,
            run_id=body.runId,
            case_id=body.caseId or (str(matched.get("id")) if matched and matched.get("id") else None),
            case_name=case_name,
            endpoint_path=path,
            method=method,
            environment_name=run_row["environment_name"] or "",
            summary=summary,
            evidence=evidence,
            created_by=auth.user_id,
        )


@router.patch("/api/defects/{defect_id}")
def update_defect(defect_id: str, body: DefectUpdate, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM defects WHERE id=? AND project_id=?",
            (defect_id, auth.project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "缺陷不存在")
        updates: list[str] = []
        params: list[Any] = []
        if body.title is not None:
            updates.append("title=?")
            params.append(body.title.strip())
        if body.severity is not None:
            updates.append("severity=?")
            params.append(body.severity)
        if body.status is not None:
            updates.append("status=?")
            params.append(body.status)
        if body.summary is not None:
            updates.append("summary=?")
            params.append(body.summary)
        if body.verificationRunId is not None:
            updates.append("verification_run_id=?")
            params.append(body.verificationRunId)
        updates.append("updated_at=?")
        params.append(rt.now())
        params.extend([defect_id, auth.project_id])
        connection.execute(f"UPDATE defects SET {', '.join(updates)} WHERE id=? AND project_id=?", tuple(params))
        updated = connection.execute("SELECT * FROM defects WHERE id=?", (defect_id,)).fetchone()
        return _defect_wire(updated)


@router.delete("/api/defects/{defect_id}")
def delete_defect(defect_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT id FROM defects WHERE id=? AND project_id=?",
            (defect_id, auth.project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "缺陷不存在")
        connection.execute("DELETE FROM defects WHERE id=? AND project_id=?", (defect_id, auth.project_id))
    return {"deleted": defect_id}

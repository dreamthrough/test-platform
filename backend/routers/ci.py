"""CI/CD integration APIs: plan trigger, quality-gate status polling, and OpenAPI spec sync."""
from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project
from ..services.allure import allure_report_info
from ..services.openapi import MAX_SPEC_BYTES, infer_document_format, parse_document
from ..services.plans import dispatch_plan_run, evaluate_quality_gate
from .specs import store_spec

router = APIRouter()


class CiTriggerRequest(BaseModel):
    idempotencyKey: str | None = None
    gitBranch: str | None = None
    commitSha: str | None = None
    pipelineUrl: str | None = None
    variables: dict[str, str] = Field(default_factory=dict)


class CiSpecSyncRequest(BaseModel):
    document: dict[str, Any] | None = None
    content: str | None = None
    sourceLabel: str = "CI 同步"


def _public_url(path: str) -> str:
    base = (os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    return f"{base}{path}" if base else path


def _first_failure(results: list[dict[str, Any]]) -> dict[str, Any] | None:
    for item in results:
        if isinstance(item, dict) and item.get("outcome") in ("failed", "error"):
            return {
                "name": item.get("name"),
                "method": item.get("method"),
                "path": item.get("path"),
                "message": item.get("message") or item.get("responseMessage") or item.get("outcome"),
            }
    return None


@router.post("/api/ci/plans/{plan_id}/trigger")
def ci_trigger_plan(
    plan_id: str,
    body: CiTriggerRequest,
    background_tasks: BackgroundTasks,
    auth: AuthContext = require_project("dev", token_scope="run"),
):
    trigger_key = None
    if body.idempotencyKey and body.idempotencyKey.strip():
        trigger_key = f"ci:{auth.project_id}:{plan_id}:{body.idempotencyKey.strip()[:120]}"
    metadata = {
        k: v
        for k, v in {
            "gitBranch": (body.gitBranch or "").strip() or None,
            "commitSha": (body.commitSha or "").strip() or None,
            "pipelineUrl": (body.pipelineUrl or "").strip() or None,
            "tokenName": auth.display_name if auth.auth_type == "token" else None,
        }.items()
        if v is not None
    }
    result = dispatch_plan_run(
        plan_id,
        auth.project_id,
        trigger_type="ci",
        triggered_by=auth.user_id or auth.username,
        trigger_key=trigger_key,
        metadata=metadata,
        variable_overrides=body.variables,
        background_tasks=background_tasks,
        raise_on_error=True,
    )
    run_id = result.get("runId")
    return {
        **result,
        "statusUrl": f"/api/ci/runs/{run_id}" if run_id else None,
        "reportUrl": _public_url(f"/#/report-detail/{run_id}") if run_id else None,
    }


@router.get("/api/ci/runs/{run_id}")
def ci_get_run_status(
    run_id: str,
    threshold: int | None = None,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT * FROM runs WHERE id=? AND project_id=?",
            (run_id, auth.project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "执行记录不存在")
        linked_plan = connection.execute(
            """SELECT tp.id, tp.name, tp.pass_rate_threshold
               FROM plan_triggers pt
               JOIN test_plans tp ON tp.id = pt.plan_id
               WHERE pt.run_id = ? AND pt.project_id = ?
               ORDER BY pt.created_at DESC LIMIT 1""",
            (run_id, auth.project_id),
        ).fetchone()
    if threshold is not None:
        gate_threshold = max(0, min(100, threshold))
    elif linked_plan is not None:
        gate_threshold = int(linked_plan["pass_rate_threshold"])
    else:
        gate_threshold = 100
    gate = evaluate_quality_gate(row, gate_threshold)
    try:
        results = json.loads(row["results_json"] or "[]")
    except (TypeError, ValueError):
        results = []
    allure = allure_report_info(run_id, row)
    return {
        "runId": row["id"],
        "name": row["name"],
        "environmentName": row["environment_name"],
        "planId": linked_plan["id"] if linked_plan else None,
        "planName": linked_plan["name"] if linked_plan else None,
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        **gate,
        "firstFailure": _first_failure(results if isinstance(results, list) else []),
        "reportUrl": _public_url(f"/#/report-detail/{run_id}"),
        "allureUrl": _public_url(allure["allureUrl"]) if allure.get("allureUrl") else None,
    }


@router.post("/api/ci/specs/sync")
def ci_sync_spec(
    body: CiSpecSyncRequest,
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    if body.document is not None:
        raw_bytes = json.dumps(body.document, ensure_ascii=False).encode("utf-8")
        if len(raw_bytes) > MAX_SPEC_BYTES:
            raise HTTPException(413, "接口文档过大，请拆分后导入（最大 20 MB）")
        document = parse_document(raw_bytes, "openapi.json")
        source_format = "json"
    elif body.content is not None and body.content.strip():
        raw_bytes = body.content.encode("utf-8")
        if len(raw_bytes) > MAX_SPEC_BYTES:
            raise HTTPException(413, "接口文档过大，请拆分后导入（最大 20 MB）")
        document = parse_document(raw_bytes, "openapi.yaml")
        source_format = infer_document_format(raw_bytes)
    else:
        raise HTTPException(400, "请提供 document（JSON 对象）或 content（OpenAPI JSON/YAML 文本）")

    label = (body.sourceLabel or "CI 同步").strip() or "CI 同步"
    result = store_spec(
        document,
        label,
        "ci",
        project_id=auth.project_id,
        raw_document=raw_bytes,
        source_format=source_format,
    )
    return {**result, "projectId": auth.project_id, "sourceLabel": label}

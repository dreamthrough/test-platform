"""Test execution runs and Allure report serving routes."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project
from ..environment_login import TOKEN_VARIABLE
from ..services.allure import allure_report_dir, maybe_backfill_allure
from ..services.analytics import compute_project_trends
from ..services.execution import (
    RunPreparationError,
    attach_run_definitions,
    build_fallback_execution_context,
    case_run_name,
    finalize_run_environment,
    prepare_run_environment,
    run_summary_wire,
    run_wire,
)
from ..services.queue import cancel_queued_run, enqueue_job, queue_status, recover_expired_leases, worker_mode
from ..services.secrets import save_environment_secrets
from .cases import case_wire
from .flows import suite_case_ids
from .recipes import resolve_run_recipes

router = APIRouter()


class RunRequest(BaseModel):
    environmentId: str | None = None
    caseIds: list[str] = Field(default_factory=list)
    suiteId: str | None = None
    flowId: str | None = None
    confirmedCaseIds: list[str] | None = None
    auth: dict[str, Any] = Field(default_factory=dict)
    secretVariables: dict[str, str] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    setupRecipeId: str | None = None
    teardownRecipeId: str | None = None


@router.get("/api/analytics/trends")
def get_analytics_trends(
    days: int = 14,
    environmentName: str | None = None,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    return compute_project_trends(auth.project_id, days=days, environment_name=environmentName or None)


@router.get("/api/runs")
def list_runs(summary: bool = False, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        if summary:
            rows = connection.execute("""
                SELECT id, status, case_total, pass_count, fail_count, skipped_count, environment_name,
                       started_at, finished_at, name, kind, allure_status, allure_error, results_json
                FROM runs WHERE project_id=? ORDER BY started_at DESC, id DESC LIMIT 100
            """, (auth.project_id,)).fetchall()
            items = []
            for row in rows:
                try:
                    parsed = json.loads(row["results_json"] or "[]")
                except (TypeError, ValueError):
                    parsed = []
                first = parsed[0] if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) else {}
                items.append(run_summary_wire(row, first.get("name"), first.get("method")))
            return {"items": items}
        rows = connection.execute(
            "SELECT * FROM runs WHERE project_id=? ORDER BY started_at DESC, id DESC LIMIT 100",
            (auth.project_id,),
        ).fetchall()
    return {"items": [run_wire(row) for row in rows]}


def ensure_allure_run(run_id: str, project_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{12}", run_id, re.IGNORECASE):
        raise HTTPException(404, "执行记录不存在")
    with rt.db() as connection:
        row = connection.execute("SELECT * FROM runs WHERE id=? AND project_id=?", (run_id, project_id)).fetchone()
    if not row:
        raise HTTPException(404, "执行记录不存在")
    maybe_backfill_allure(run_id, row)


@router.get("/api/runs/{run_id}/allure")
def redirect_to_allure_report(run_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    ensure_allure_run(run_id, auth.project_id)
    report = allure_report_dir(run_id) / "index.html"
    if not report.is_file():
        raise HTTPException(404, "Allure 报告尚未生成")
    return RedirectResponse(url=f"/api/runs/{run_id}/allure/", status_code=307)


@router.get("/api/runs/{run_id}/allure/")
@router.get("/api/runs/{run_id}/allure/{asset_path:path}")
def serve_allure_report(run_id: str, asset_path: str = "index.html", auth: AuthContext = require_project("viewer", token_scope="read")):
    ensure_allure_run(run_id, auth.project_id)
    base = allure_report_dir(run_id).resolve()
    target = (base / (asset_path or "index.html")).resolve()
    if not target.is_file() or base not in target.parents:
        raise HTTPException(404, "Allure 报告资源不存在")
    return FileResponse(target)


@router.get("/api/runs/queue")
def get_run_queue(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        return queue_status(connection, auth.project_id)


@router.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str, auth: AuthContext = require_project("dev", token_scope="run")):
    with rt.db() as connection:
        return cancel_queued_run(connection, run_id, auth.project_id)


@router.post("/api/runs/queue/recover")
def recover_stuck_queue_jobs(auth: AuthContext = require_project("qa", token_scope="run")):
    with rt.db() as connection:
        recovered = recover_expired_leases(connection)
    return {"recovered": recovered}


@router.get("/api/runs/{run_id}")
def get_run(run_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute("SELECT * FROM runs WHERE id=? AND project_id=?", (run_id, auth.project_id)).fetchone()
    if not row:
        raise HTTPException(404, "执行记录不存在")
    maybe_backfill_allure(run_id, row)
    with rt.db() as connection:
        refreshed = connection.execute("SELECT * FROM runs WHERE id=? AND project_id=?", (run_id, auth.project_id)).fetchone()
        target = refreshed or row
        fallback_context = None
        if not ("context_json" in target.keys() and target["context_json"]):
            fallback_context = build_fallback_execution_context(connection, auth.project_id, target["environment_name"])
    return run_wire(target, fallback_context=fallback_context)


@router.post("/api/runs")
def create_run(body: RunRequest, background_tasks: BackgroundTasks, auth_ctx: AuthContext = require_project("dev", token_scope="run")):
    pid = auth_ctx.project_id
    if sum(bool(source) for source in (body.caseIds, body.suiteId, body.flowId)) != 1:
        raise HTTPException(400, "请选择用例、测试套件或业务流")
    with rt.db() as connection:
        if body.environmentId is not None:
            env = connection.execute(
                "SELECT * FROM environments WHERE id=? AND project_id=?", (body.environmentId, pid)
            ).fetchone()
            if not env:
                raise HTTPException(404, "所选运行环境不存在")
        else:
            env = connection.execute("SELECT * FROM environments WHERE project_id=? AND is_active=1", (pid,)).fetchone()
            if not env:
                raise HTTPException(400, "请先激活或指定一个环境")
        if not env["base_url"]:
            raise HTTPException(400, "请先设置目标环境的 Base URL")
        case_ids = list(dict.fromkeys(body.caseIds))
        kind = "cases"
        setup_recipe_id = body.setupRecipeId
        teardown_recipe_id = body.teardownRecipeId
        if body.suiteId:
            suite = connection.execute(
                "SELECT name, setup_recipe_id, teardown_recipe_id FROM suites WHERE id=? AND project_id=?",
                (body.suiteId, pid),
            ).fetchone()
            if not suite:
                raise HTTPException(404, "测试套件不存在")
            case_ids = suite_case_ids(connection, body.suiteId)
            name, kind = suite["name"], "suite"
            setup_recipe_id = setup_recipe_id or suite["setup_recipe_id"]
            teardown_recipe_id = teardown_recipe_id or suite["teardown_recipe_id"]
        elif body.flowId:
            flow = connection.execute("SELECT case_id FROM flows WHERE id=? AND project_id=?", (body.flowId, pid)).fetchone()
            if not flow:
                raise HTTPException(404, "业务流不存在")
            case_ids = [flow["case_id"]]
            kind = "flow"
        if not case_ids:
            raise HTTPException(400, "测试套件尚未添加用例")
        rows = connection.execute(
            f"SELECT * FROM cases WHERE project_id=? AND id IN ({','.join('?' for _ in case_ids)}) AND enabled=1",
            [pid, *case_ids],
        ).fetchall()
        if not rows:
            raise HTTPException(400, "所选用例不存在或已停用")
        eligible = {row["id"]: row for row in rows if row["environment_id"] in (None, env["id"])}
        if body.confirmedCaseIds is not None and [case_id for case_id in case_ids if case_id in eligible] != body.confirmedCaseIds:
            raise HTTPException(409, "可执行用例已变更，请重新核对执行范围")
        cases = [case_wire(eligible[case_id]) for case_id in case_ids if case_id in eligible]
        if not cases:
            raise HTTPException(400, f"所选用例不适用于当前环境「{env['name']}」")
        attach_run_definitions(connection, cases, eligible)
        if kind != "suite":
            name = case_run_name(cases[0]["name"], len(cases))
            if len(cases) == 1 and cases[0].get("steps"):
                kind = "flow"
        try:
            prepared = prepare_run_environment(
                connection,
                env,
                cases,
                request_auth=body.auth,
                request_secret_variables=body.secretVariables,
                request_settings=body.settings,
            )
        except RunPreparationError as error:
            raise HTTPException(error.status_code, error.detail) from None
        setup_steps, teardown_steps = resolve_run_recipes(connection, pid, setup_recipe_id, teardown_recipe_id)
    try:
        env_payload, token = finalize_run_environment(prepared)
    except RunPreparationError as error:
        raise HTTPException(error.status_code, error.detail) from None
    if setup_steps:
        env_payload["setup_steps"] = setup_steps
    if teardown_steps:
        env_payload["teardown_steps"] = teardown_steps
    login = prepared.needs_login
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (env["id"], pid)
        ).fetchone()
        if not current or any(current[key] != env[key] for key in ("id", "base_url", "auth_type")):
            raise HTTPException(409, "目标环境配置已变更，请刷新后重新运行")
        if login:
            definitions = [item for item in json.loads(current["variables_json"]) if item["name"] != TOKEN_VARIABLE]
            definitions.append({"name": TOKEN_VARIABLE, "secret": True})
            connection.execute("UPDATE environments SET variables_json=?, updated_at=? WHERE id=? AND project_id=?",
                               (json.dumps(definitions, ensure_ascii=False), rt.now(), env["id"], pid))
            if prepared.has_stored_secrets and token:
                save_environment_secrets(
                    connection, env["id"], secret_variables={TOKEN_VARIABLE: token}, updated_by=auth_ctx.user_id
                )
        run_id = uuid.uuid4().hex[:12]
        context_json = (
            json.dumps(env_payload["execution_context"], ensure_ascii=False)
            if env_payload.get("execution_context")
            else None
        )
        connection.execute("""INSERT INTO runs(id,project_id,created_by,status,case_total,environment_name,started_at,name,kind,skipped_count,context_json)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, pid, auth_ctx.user_id, "queued", len(cases), env["name"], rt.now(), name, kind, len(case_ids) - len(cases), context_json))
        external = worker_mode() == "external"
        if external:
            enqueue_job(
                connection,
                project_id=pid,
                environment_id=env["id"],
                run_id=run_id,
                env_payload=env_payload,
                cases=cases,
            )
    if not external:
        background_tasks.add_task(rt.run_pytest, run_id, env_payload, cases)
    with rt.db() as connection:
        row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    run = run_wire(row)
    if login:
        # Return the new value only to the browser that started this run; reports contain no credentials.
        return JSONResponse({**run, "environmentVariableUpdate": {"environmentId": env["id"], "accessToken": token}},
                            headers={"Cache-Control": "no-store"})
    return run

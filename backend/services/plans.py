"""Test plan serialization, quality gate evaluation, and unified run dispatching."""
from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import BackgroundTasks, HTTPException

from ..runtime import rt
from ..environment_login import TOKEN_VARIABLE
from .cron import next_fire_time
from .execution import (
    RunPreparationError,
    attach_run_definitions,
    finalize_run_environment,
    prepare_run_environment,
    run_wire,
)
from .queue import enqueue_job, worker_mode
from .secrets import save_environment_secrets
from ..routers.cases import case_wire
from ..routers.flows import suite_case_ids
from ..routers.recipes import resolve_run_recipes


def evaluate_quality_gate(run_row, threshold: int = 100) -> dict[str, Any]:
    case_total = int(run_row["case_total"] or 0)
    pass_count = int(run_row["pass_count"] or 0)
    fail_count = int(run_row["fail_count"] or 0)
    skipped_count = int(run_row["skipped_count"] or 0)
    status = str(run_row["status"] or "queued")
    finished = status not in {"queued", "running"}
    pass_rate = round(pass_count * 100.0 / case_total, 1) if case_total > 0 else 0.0
    gate_threshold = max(0, min(100, int(threshold)))
    gate_passed = bool(finished and status != "error" and case_total > 0 and pass_rate >= gate_threshold)
    return {
        "status": status,
        "finished": finished,
        "caseTotal": case_total,
        "passCount": pass_count,
        "failCount": fail_count,
        "skippedCount": skipped_count,
        "passRate": pass_rate,
        "gateThreshold": gate_threshold,
        "gatePassed": gate_passed,
    }


def plan_wire(
    row,
    *,
    environment_name: str | None = None,
    last_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        target_ids = json.loads(row["target_ids_json"] or "[]")
    except (TypeError, ValueError):
        target_ids = []
    cron_expr = (row["cron_expr"] or "").strip() or None
    tz_name = row["timezone"] or "Asia/Shanghai"
    enabled = bool(row["enabled"])
    next_run_at = None
    if enabled and cron_expr:
        try:
            next_run_at = next_fire_time(cron_expr, tz_name)
        except ValueError:
            next_run_at = None
    return {
        "id": row["id"],
        "projectId": row["project_id"],
        "name": row["name"],
        "description": row["description"] or "",
        "environmentId": row["environment_id"],
        "environmentName": environment_name or "",
        "targetType": row["target_type"],
        "targetIds": target_ids if isinstance(target_ids, list) else [],
        "cronExpr": cron_expr,
        "timezone": tz_name,
        "enabled": enabled,
        "concurrencyPolicy": row["concurrency_policy"] or "skip",
        "passRateThreshold": int(row["pass_rate_threshold"] if row["pass_rate_threshold"] is not None else 100),
        "notifyChannel": row["notify_channel"] or "none",
        "notifyOn": row["notify_on"] or "failure",
        "hasWebhook": bool(row["notify_webhook_ciphertext"]),
        "setupRecipeId": row["setup_recipe_id"] if "setup_recipe_id" in row.keys() else None,
        "teardownRecipeId": row["teardown_recipe_id"] if "teardown_recipe_id" in row.keys() else None,
        "lastTriggeredAt": row["last_triggered_at"],
        "nextRunAt": next_run_at,
        "lastRun": last_run,
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def trigger_wire(row, *, run_row=None, threshold: int = 100) -> dict[str, Any]:
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
    except (TypeError, ValueError):
        metadata = {}
    run_summary = None
    if run_row is not None:
        gate = evaluate_quality_gate(run_row, threshold)
        run_summary = {
            "id": run_row["id"],
            "name": run_row["name"],
            "environmentName": run_row["environment_name"],
            "startedAt": run_row["started_at"],
            "finishedAt": run_row["finished_at"],
            **gate,
        }
    return {
        "id": row["id"],
        "planId": row["plan_id"],
        "triggerType": row["trigger_type"],
        "triggerKey": row["trigger_key"],
        "runId": row["run_id"],
        "status": row["status"],
        "message": row["message"],
        "triggeredBy": row["triggered_by"],
        "metadata": metadata if isinstance(metadata, dict) else {},
        "notifiedAt": row["notified_at"],
        "notifyError": row["notify_error"],
        "createdAt": row["created_at"],
        "run": run_summary,
    }


def _record_non_run_trigger(
    connection,
    project_id: str,
    plan_id: str,
    *,
    trigger_type: str,
    trigger_key: str | None,
    status: str,
    message: str,
    triggered_by: str | None,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    trigger_id = uuid.uuid4().hex[:12]
    now_str = rt.now()
    if trigger_key:
        existing = connection.execute(
            "SELECT * FROM plan_triggers WHERE trigger_key=?",
            (trigger_key,),
        ).fetchone()
        if existing:
            return trigger_wire(existing)
    connection.execute(
        """INSERT INTO plan_triggers
           (id, project_id, plan_id, trigger_type, trigger_key, run_id, status, message, triggered_by, metadata_json, created_at)
           VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)""",
        (
            trigger_id,
            project_id,
            plan_id,
            trigger_type,
            trigger_key,
            status,
            message[:500],
            triggered_by,
            json.dumps(metadata, ensure_ascii=False),
            now_str,
        ),
    )
    row = connection.execute("SELECT * FROM plan_triggers WHERE id=?", (trigger_id,)).fetchone()
    return trigger_wire(row)


def dispatch_plan_run(
    plan_id: str,
    project_id: str,
    *,
    trigger_type: str,
    triggered_by: str | None = None,
    trigger_key: str | None = None,
    metadata: dict[str, Any] | None = None,
    variable_overrides: dict[str, str] | None = None,
    background_tasks: BackgroundTasks | None = None,
    raise_on_error: bool = True,
) -> dict[str, Any]:
    """Resolve plan targets, check idempotency/concurrency, and enqueue or run pytest."""
    meta = dict(metadata or {})

    with rt.db() as connection:
        if trigger_key:
            existing = connection.execute(
                "SELECT * FROM plan_triggers WHERE trigger_key=?",
                (trigger_key,),
            ).fetchone()
            if existing:
                existing_run = (
                    connection.execute("SELECT * FROM runs WHERE id=?", (existing["run_id"],)).fetchone()
                    if existing["run_id"]
                    else None
                )
                plan_row = connection.execute("SELECT pass_rate_threshold FROM test_plans WHERE id=?", (plan_id,)).fetchone()
                threshold = int(plan_row["pass_rate_threshold"]) if plan_row else 100
                return {
                    "deduplicated": True,
                    "status": existing["status"],
                    "runId": existing["run_id"],
                    "trigger": trigger_wire(existing, run_row=existing_run, threshold=threshold),
                    "run": run_wire(existing_run) if existing_run else None,
                }

        plan = connection.execute(
            "SELECT * FROM test_plans WHERE id=? AND project_id=?",
            (plan_id, project_id),
        ).fetchone()
        if not plan:
            raise HTTPException(404, "执行计划不存在")

        threshold = int(plan["pass_rate_threshold"] if plan["pass_rate_threshold"] is not None else 100)

        # Concurrency guard: skip if a previous run of this plan is still queued/running.
        if (plan["concurrency_policy"] or "skip") == "skip":
            active_run = connection.execute(
                """SELECT r.id, r.status
                   FROM plan_triggers pt
                   JOIN runs r ON r.id = pt.run_id
                   WHERE pt.plan_id = ? AND r.status IN ('queued', 'running')
                   ORDER BY pt.created_at DESC LIMIT 1""",
                (plan_id,),
            ).fetchone()
            if active_run:
                skipped = _record_non_run_trigger(
                    connection,
                    project_id,
                    plan_id,
                    trigger_type=trigger_type,
                    trigger_key=trigger_key,
                    status="skipped",
                    message=f"上一次执行（{active_run['id']}）仍在运行，已按并发策略跳过",
                    triggered_by=triggered_by,
                    metadata=meta,
                )
                return {
                    "deduplicated": False,
                    "status": "skipped",
                    "runId": None,
                    "trigger": skipped,
                    "run": None,
                }

        env = connection.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?",
            (plan["environment_id"], project_id),
        ).fetchone()
        if not env or not env["base_url"]:
            msg = "计划绑定的运行环境不存在或未配置 Base URL"
            if not raise_on_error:
                err_trigger = _record_non_run_trigger(
                    connection,
                    project_id,
                    plan_id,
                    trigger_type=trigger_type,
                    trigger_key=trigger_key,
                    status="error",
                    message=msg,
                    triggered_by=triggered_by,
                    metadata=meta,
                )
                return {"deduplicated": False, "status": "error", "runId": None, "trigger": err_trigger, "run": None}
            raise HTTPException(400, msg)

        try:
            target_ids = json.loads(plan["target_ids_json"] or "[]")
        except (TypeError, ValueError):
            target_ids = []
        target_type = plan["target_type"]
        case_ids: list[str] = []
        kind = "cases"
        if target_type == "suite":
            if not target_ids:
                msg = "计划未选择测试套件"
                if not raise_on_error:
                    err_trigger = _record_non_run_trigger(
                        connection, project_id, plan_id, trigger_type=trigger_type, trigger_key=trigger_key,
                        status="error", message=msg, triggered_by=triggered_by, metadata=meta,
                    )
                    return {"deduplicated": False, "status": "error", "runId": None, "trigger": err_trigger, "run": None}
                raise HTTPException(400, msg)
            seen: set[str] = set()
            for suite_id in target_ids:
                suite = connection.execute(
                    "SELECT id FROM suites WHERE id=? AND project_id=?",
                    (suite_id, project_id),
                ).fetchone()
                if not suite:
                    continue
                for cid in suite_case_ids(connection, suite_id):
                    if cid not in seen:
                        seen.add(cid)
                        case_ids.append(cid)
            kind = "suite"
        elif target_type == "flow":
            seen_flow_cases: set[str] = set()
            for flow_id in target_ids:
                flow = connection.execute(
                    "SELECT case_id FROM flows WHERE id=? AND project_id=?",
                    (flow_id, project_id),
                ).fetchone()
                if flow and flow["case_id"] not in seen_flow_cases:
                    seen_flow_cases.add(flow["case_id"])
                    case_ids.append(flow["case_id"])
            kind = "flow"
        else:
            case_ids = list(dict.fromkeys(str(item) for item in target_ids if item))
            kind = "cases"

        if not case_ids:
            msg = "执行计划没有找到任何可执行的用例"
            if not raise_on_error:
                err_trigger = _record_non_run_trigger(
                    connection, project_id, plan_id, trigger_type=trigger_type, trigger_key=trigger_key,
                    status="error", message=msg, triggered_by=triggered_by, metadata=meta,
                )
                return {"deduplicated": False, "status": "error", "runId": None, "trigger": err_trigger, "run": None}
            raise HTTPException(400, msg)

        rows = connection.execute(
            f"SELECT * FROM cases WHERE project_id=? AND id IN ({','.join('?' for _ in case_ids)}) AND enabled=1",
            [project_id, *case_ids],
        ).fetchall()
        eligible = {row["id"]: row for row in rows if row["environment_id"] in (None, env["id"])}
        cases = [case_wire(eligible[cid]) for cid in case_ids if cid in eligible]
        if not cases:
            msg = f"计划所选用例已停用或不适用于环境「{env['name']}」"
            if not raise_on_error:
                err_trigger = _record_non_run_trigger(
                    connection, project_id, plan_id, trigger_type=trigger_type, trigger_key=trigger_key,
                    status="error", message=msg, triggered_by=triggered_by, metadata=meta,
                )
                return {"deduplicated": False, "status": "error", "runId": None, "trigger": err_trigger, "run": None}
            raise HTTPException(400, msg)

        attach_run_definitions(connection, cases, eligible)

        try:
            prepared = prepare_run_environment(
                connection,
                env,
                cases,
                variable_overrides=variable_overrides,
            )
        except RunPreparationError as error:
            if not raise_on_error:
                err_trigger = _record_non_run_trigger(
                    connection, project_id, plan_id, trigger_type=trigger_type, trigger_key=trigger_key,
                    status="error", message=error.summary, triggered_by=triggered_by, metadata=meta,
                )
                return {"deduplicated": False, "status": "error", "runId": None, "trigger": err_trigger, "run": None}
            raise HTTPException(error.status_code, error.detail) from None

        setup_steps, teardown_steps = resolve_run_recipes(
            connection,
            project_id,
            plan["setup_recipe_id"] if "setup_recipe_id" in plan.keys() else None,
            plan["teardown_recipe_id"] if "teardown_recipe_id" in plan.keys() else None,
        )

    try:
        env_payload, token = finalize_run_environment(prepared)
    except RunPreparationError as error:
        if not raise_on_error:
            with rt.db() as err_conn:
                err_conn.execute("BEGIN IMMEDIATE")
                err_trigger = _record_non_run_trigger(
                    err_conn, project_id, plan_id, trigger_type=trigger_type, trigger_key=trigger_key,
                    status="error", message=error.summary, triggered_by=triggered_by, metadata=meta,
                )
            return {"deduplicated": False, "status": "error", "runId": None, "trigger": err_trigger, "run": None}
        raise HTTPException(error.status_code, error.detail) from None
    if setup_steps:
        env_payload["setup_steps"] = setup_steps
    if teardown_steps:
        env_payload["teardown_steps"] = teardown_steps

    run_id = uuid.uuid4().hex[:12]
    trigger_id = uuid.uuid4().hex[:12]
    now_str = rt.now()
    run_name = plan["name"]

    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if trigger_key:
            existing = connection.execute(
                "SELECT * FROM plan_triggers WHERE trigger_key=?",
                (trigger_key,),
            ).fetchone()
            if existing:
                existing_run = (
                    connection.execute("SELECT * FROM runs WHERE id=?", (existing["run_id"],)).fetchone()
                    if existing["run_id"]
                    else None
                )
                return {
                    "deduplicated": True,
                    "status": existing["status"],
                    "runId": existing["run_id"],
                    "trigger": trigger_wire(existing, run_row=existing_run, threshold=threshold),
                    "run": run_wire(existing_run) if existing_run else None,
                }
        if prepared.needs_login and prepared.has_stored_secrets and token:
            save_environment_secrets(
                connection, env["id"], secret_variables={TOKEN_VARIABLE: token}, updated_by=triggered_by
            )
        context_json = (
            json.dumps(env_payload["execution_context"], ensure_ascii=False)
            if env_payload.get("execution_context")
            else None
        )
        connection.execute(
            """INSERT INTO runs
               (id, project_id, created_by, status, case_total, environment_name, started_at, name, kind, skipped_count, context_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, project_id, triggered_by, "queued", len(cases), env["name"], now_str, run_name, kind, len(case_ids) - len(cases), context_json),
        )
        connection.execute(
            """INSERT INTO plan_triggers
               (id, project_id, plan_id, trigger_type, trigger_key, run_id, status, message, triggered_by, metadata_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'triggered', NULL, ?, ?, ?)""",
            (
                trigger_id,
                project_id,
                plan_id,
                trigger_type,
                trigger_key,
                run_id,
                triggered_by,
                json.dumps(meta, ensure_ascii=False),
                now_str,
            ),
        )
        connection.execute(
            "UPDATE test_plans SET last_triggered_at=?, updated_at=? WHERE id=? AND project_id=?",
            (now_str, now_str, plan_id, project_id),
        )
        external = worker_mode() == "external"
        if external:
            enqueue_job(
                connection,
                project_id=project_id,
                environment_id=env["id"],
                run_id=run_id,
                env_payload=env_payload,
                cases=cases,
            )

    if not external:
        if background_tasks is not None:
            background_tasks.add_task(rt.run_pytest, run_id, env_payload, cases)
        else:
            rt.run_pytest(run_id, env_payload, cases)

    with rt.db() as connection:
        run_row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        trig_row = connection.execute("SELECT * FROM plan_triggers WHERE id=?", (trigger_id,)).fetchone()
    return {
        "deduplicated": False,
        "status": "triggered",
        "runId": run_id,
        "trigger": trigger_wire(trig_row, run_row=run_row, threshold=threshold),
        "run": run_wire(run_row) if run_row else None,
    }

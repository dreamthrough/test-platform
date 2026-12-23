"""Server-side test plan CRUD, manual trigger, history, and webhook test routes."""
from __future__ import annotations

import json
import uuid
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project
from ..security.crypto import decrypt_secret, encrypt_secret
from ..services.cron import parse_cron, validate_timezone
from ..services.notifier import build_notification_payload, send_webhook, validate_webhook_url
from ..services.plans import dispatch_plan_run, evaluate_quality_gate, plan_wire, trigger_wire

router = APIRouter()


class PlanPayload(BaseModel):
    name: str
    description: str = ""
    environmentId: str
    targetType: Literal["suite", "flow", "cases"] = "cases"
    targetIds: list[str] = Field(default_factory=list)
    cronExpr: str | None = None
    timezone: str = "Asia/Shanghai"
    enabled: bool = True
    concurrencyPolicy: Literal["skip", "queue"] = "skip"
    passRateThreshold: int = Field(default=100, ge=0, le=100)
    notifyChannel: Literal["none", "feishu", "wecom", "dingtalk", "webhook"] = "none"
    notifyOn: Literal["failure", "always"] = "failure"
    notifyWebhookUrl: str | None = None
    clearWebhook: bool = False
    setupRecipeId: str | None = None
    teardownRecipeId: str | None = None


class ManualTriggerRequest(BaseModel):
    variables: dict[str, str] = Field(default_factory=dict)


class TestNotifyRequest(BaseModel):
    notifyChannel: Literal["none", "feishu", "wecom", "dingtalk", "webhook"] | None = None
    notifyWebhookUrl: str | None = None


def _validate_plan_fields(connection, project_id: str, body: PlanPayload) -> tuple[str, str | None, str, str | None]:
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请输入计划名称")
    env = connection.execute(
        "SELECT id, name FROM environments WHERE id=? AND project_id=?",
        (body.environmentId, project_id),
    ).fetchone()
    if not env:
        raise HTTPException(404, "所选运行环境不存在")
    target_ids = list(dict.fromkeys(str(item).strip() for item in body.targetIds if str(item).strip()))
    if not target_ids:
        raise HTTPException(400, "请至少选择一个执行对象（套件、业务流或用例）")
    cron_expr = (body.cronExpr or "").strip() or None
    if cron_expr:
        try:
            parse_cron(cron_expr)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    tz_name = (body.timezone or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        validate_timezone(tz_name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None

    encrypted_webhook: str | None = None
    if body.notifyWebhookUrl is not None and body.notifyWebhookUrl.strip():
        try:
            validated_url = validate_webhook_url(body.notifyWebhookUrl)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        encrypted_webhook = encrypt_secret(validated_url)
    return name, cron_expr, tz_name, encrypted_webhook


def _serialize_plan_with_context(connection, row) -> dict:
    env = connection.execute("SELECT name FROM environments WHERE id=?", (row["environment_id"],)).fetchone()
    trig = connection.execute(
        """SELECT r.*
           FROM plan_triggers pt
           JOIN runs r ON r.id = pt.run_id
           WHERE pt.plan_id = ? AND pt.run_id IS NOT NULL
           ORDER BY pt.created_at DESC LIMIT 1""",
        (row["id"],),
    ).fetchone()
    threshold = int(row["pass_rate_threshold"] if row["pass_rate_threshold"] is not None else 100)
    last_run = None
    if trig is not None:
        last_run = {
            "id": trig["id"],
            "name": trig["name"],
            "startedAt": trig["started_at"],
            "finishedAt": trig["finished_at"],
            **evaluate_quality_gate(trig, threshold),
        }
    return plan_wire(row, environment_name=env["name"] if env else "", last_run=last_run)


@router.get("/api/plans")
def list_plans(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            "SELECT * FROM test_plans WHERE project_id=? ORDER BY updated_at DESC, id DESC",
            (auth.project_id,),
        ).fetchall()
        items = [_serialize_plan_with_context(connection, row) for row in rows]
    return {"items": items}


@router.post("/api/plans")
def create_plan(body: PlanPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    plan_id = uuid.uuid4().hex[:12]
    now_str = rt.now()
    with rt.db() as connection:
        name, cron_expr, tz_name, encrypted_webhook = _validate_plan_fields(connection, auth.project_id, body)
        target_ids = list(dict.fromkeys(str(item).strip() for item in body.targetIds if str(item).strip()))
        connection.execute(
            """INSERT INTO test_plans
               (id, project_id, name, description, environment_id, target_type, target_ids_json,
                cron_expr, timezone, enabled, concurrency_policy, pass_rate_threshold,
                notify_channel, notify_on, notify_webhook_ciphertext,
                setup_recipe_id, teardown_recipe_id, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                plan_id,
                auth.project_id,
                name,
                body.description.strip(),
                body.environmentId,
                body.targetType,
                json.dumps(target_ids, ensure_ascii=False),
                cron_expr,
                tz_name,
                1 if body.enabled else 0,
                body.concurrencyPolicy,
                body.passRateThreshold,
                body.notifyChannel,
                body.notifyOn,
                encrypted_webhook,
                body.setupRecipeId or None,
                body.teardownRecipeId or None,
                auth.user_id,
                now_str,
                now_str,
            ),
        )
        row = connection.execute("SELECT * FROM test_plans WHERE id=?", (plan_id,)).fetchone()
        return _serialize_plan_with_context(connection, row)


@router.put("/api/plans/{plan_id}")
def update_plan(plan_id: str, body: PlanPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    now_str = rt.now()
    with rt.db() as connection:
        existing = connection.execute(
            "SELECT * FROM test_plans WHERE id=? AND project_id=?",
            (plan_id, auth.project_id),
        ).fetchone()
        if not existing:
            raise HTTPException(404, "执行计划不存在")
        name, cron_expr, tz_name, encrypted_webhook = _validate_plan_fields(connection, auth.project_id, body)
        target_ids = list(dict.fromkeys(str(item).strip() for item in body.targetIds if str(item).strip()))
        if body.clearWebhook:
            next_webhook = None
        elif encrypted_webhook is not None:
            next_webhook = encrypted_webhook
        else:
            next_webhook = existing["notify_webhook_ciphertext"]
        connection.execute(
            """UPDATE test_plans
               SET name=?, description=?, environment_id=?, target_type=?, target_ids_json=?,
                   cron_expr=?, timezone=?, enabled=?, concurrency_policy=?, pass_rate_threshold=?,
                   notify_channel=?, notify_on=?, notify_webhook_ciphertext=?,
                   setup_recipe_id=?, teardown_recipe_id=?, updated_at=?
               WHERE id=? AND project_id=?""",
            (
                name,
                body.description.strip(),
                body.environmentId,
                body.targetType,
                json.dumps(target_ids, ensure_ascii=False),
                cron_expr,
                tz_name,
                1 if body.enabled else 0,
                body.concurrencyPolicy,
                body.passRateThreshold,
                body.notifyChannel,
                body.notifyOn,
                next_webhook,
                body.setupRecipeId or None,
                body.teardownRecipeId or None,
                now_str,
                plan_id,
                auth.project_id,
            ),
        )
        row = connection.execute("SELECT * FROM test_plans WHERE id=?", (plan_id,)).fetchone()
        return _serialize_plan_with_context(connection, row)


@router.delete("/api/plans/{plan_id}")
def delete_plan(plan_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        existing = connection.execute(
            "SELECT id FROM test_plans WHERE id=? AND project_id=?",
            (plan_id, auth.project_id),
        ).fetchone()
        if not existing:
            raise HTTPException(404, "执行计划不存在")
        connection.execute("DELETE FROM plan_triggers WHERE plan_id=? AND project_id=?", (plan_id, auth.project_id))
        connection.execute("DELETE FROM test_plans WHERE id=? AND project_id=?", (plan_id, auth.project_id))
    return {"deleted": plan_id}


@router.post("/api/plans/{plan_id}/trigger")
def trigger_plan_manual(
    plan_id: str,
    body: ManualTriggerRequest,
    background_tasks: BackgroundTasks,
    auth: AuthContext = require_project("dev", token_scope="run"),
):
    return dispatch_plan_run(
        plan_id,
        auth.project_id,
        trigger_type="manual",
        triggered_by=auth.user_id,
        variable_overrides=body.variables,
        background_tasks=background_tasks,
        raise_on_error=True,
    )


@router.get("/api/plans/{plan_id}/triggers")
def list_plan_triggers(plan_id: str, limit: int = 30, auth: AuthContext = require_project("viewer", token_scope="read")):
    capped = max(1, min(100, limit))
    with rt.db() as connection:
        plan = connection.execute(
            "SELECT id, pass_rate_threshold FROM test_plans WHERE id=? AND project_id=?",
            (plan_id, auth.project_id),
        ).fetchone()
        if not plan:
            raise HTTPException(404, "执行计划不存在")
        threshold = int(plan["pass_rate_threshold"] if plan["pass_rate_threshold"] is not None else 100)
        rows = connection.execute(
            """SELECT * FROM plan_triggers
               WHERE plan_id=? AND project_id=?
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            (plan_id, auth.project_id, capped),
        ).fetchall()
        run_ids = [r["run_id"] for r in rows if r["run_id"]]
        runs_by_id = {}
        if run_ids:
            run_rows = connection.execute(
                f"SELECT * FROM runs WHERE id IN ({','.join('?' for _ in run_ids)})",
                run_ids,
            ).fetchall()
            runs_by_id = {r["id"]: r for r in run_rows}
        items = [trigger_wire(r, run_row=runs_by_id.get(r["run_id"]), threshold=threshold) for r in rows]
    return {"items": items}


@router.post("/api/plans/{plan_id}/test-notify")
def test_plan_notification(
    plan_id: str,
    body: TestNotifyRequest,
    auth: AuthContext = require_project("qa", token_scope="write"),
):
    with rt.db() as connection:
        plan = connection.execute(
            "SELECT * FROM test_plans WHERE id=? AND project_id=?",
            (plan_id, auth.project_id),
        ).fetchone()
        if not plan:
            raise HTTPException(404, "执行计划不存在")
        env = connection.execute("SELECT name FROM environments WHERE id=?", (plan["environment_id"],)).fetchone()
    channel = body.notifyChannel or plan["notify_channel"] or "webhook"
    if channel == "none":
        raise HTTPException(400, "请先选择通知渠道（飞书 / 企业微信 / 钉钉 / 通用 Webhook）")
    if body.notifyWebhookUrl and body.notifyWebhookUrl.strip():
        try:
            webhook_url = validate_webhook_url(body.notifyWebhookUrl)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
    elif plan["notify_webhook_ciphertext"]:
        webhook_url = decrypt_secret(plan["notify_webhook_ciphertext"])
    else:
        raise HTTPException(400, "请先填写或保存 Webhook 地址")

    payload = build_notification_payload(
        channel,
        plan_name=plan["name"],
        environment_name=env["name"] if env else plan["environment_id"],
        run_id="test00000000",
        status="passed",
        pass_count=1,
        fail_count=0,
        case_total=1,
        pass_rate=100.0,
        gate_passed=True,
        gate_threshold=int(plan["pass_rate_threshold"] if plan["pass_rate_threshold"] is not None else 100),
        first_failure=None,
        trigger_type="test",
    )
    try:
        send_webhook(webhook_url, payload)
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"ok": True, "channel": channel}

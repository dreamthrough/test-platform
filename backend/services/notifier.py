"""Webhook alert notification service supporting Feishu, WeCom, DingTalk, and generic HTTP."""
from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..runtime import rt
from ..security.crypto import decrypt_secret


def validate_webhook_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Webhook 地址必须为有效的 http:// 或 https:// 链接")
    if any(ord(ch) <= 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Webhook 地址不能包含空白或控制字符")
    return cleaned


def _public_base_url() -> str:
    return (os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")


def _first_failure_summary(results: list[dict[str, Any]]) -> str | None:
    for item in results:
        if item.get("outcome") in ("failed", "error"):
            msg = item.get("message") or item.get("responseMessage") or item.get("outcome")
            return f"{item.get('name', '未命名用例')}：{msg}"
    return None


def build_notification_payload(
    channel: str,
    *,
    plan_name: str,
    environment_name: str,
    run_id: str,
    status: str,
    pass_count: int,
    fail_count: int,
    case_total: int,
    pass_rate: float,
    gate_passed: bool,
    gate_threshold: int,
    first_failure: str | None = None,
    trigger_type: str = "manual",
) -> dict[str, Any]:
    report_path = f"/#/report-detail/{run_id}"
    report_url = f"{_public_base_url()}{report_path}" if _public_base_url() else report_path
    verdict = "通过" if gate_passed else "未通过"
    lines = [
        f"计划：{plan_name}",
        f"环境：{environment_name} ｜ 触发方式：{trigger_type}",
        f"结果：{verdict}（通过 {pass_count}/{case_total}，失败 {fail_count}，通过率 {pass_rate}% / 门禁 {gate_threshold}%）",
    ]
    if first_failure:
        lines.append(f"首个失败：{first_failure}")
    lines.append(f"报告：{report_url}")
    summary_text = "\n".join(lines)

    if channel == "feishu":
        return {
            "msg_type": "text",
            "content": {"text": f"【接口自动化测试 · {verdict}】\n{summary_text}"},
        }
    if channel == "wecom":
        return {
            "msg_type": "markdown",
            "markdown": {"content": f"### 接口自动化测试 · {verdict}\n" + "\n".join(f"> {line}" for line in lines)},
        }
    if channel == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {
                "title": f"接口自动化测试 · {verdict} · {plan_name}",
                "text": f"### 接口自动化测试 · {verdict}\n\n" + "\n\n".join(lines),
            },
        }
    return {
        "event": "test_plan.completed",
        "plan": plan_name,
        "environment": environment_name,
        "triggerType": trigger_type,
        "runId": run_id,
        "status": status,
        "passCount": pass_count,
        "failCount": fail_count,
        "caseTotal": case_total,
        "passRate": pass_rate,
        "gateThreshold": gate_threshold,
        "gatePassed": gate_passed,
        "firstFailure": first_failure,
        "reportUrl": report_url,
    }


def send_webhook(url: str, payload: dict[str, Any]) -> None:
    last_error: Exception | None = None
    for _ in range(2):
        try:
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
                response = client.post(url, json=payload)
            if response.is_success:
                return
            last_error = ValueError(f"Webhook 返回 HTTP {response.status_code}")
        except httpx.HTTPError as exc:
            last_error = ValueError(f"Webhook 网络请求失败：{type(exc).__name__}")
    raise last_error or ValueError("Webhook 发送失败")


def notify_for_completed_run(run_id: str) -> None:
    """Best-effort notification hook triggered when a run linked to a test plan finishes."""
    with rt.db() as connection:
        row = connection.execute(
            """SELECT pt.id AS trigger_id, pt.trigger_type, pt.notified_at,
                      tp.name AS plan_name, tp.notify_channel, tp.notify_on,
                      tp.notify_webhook_ciphertext, tp.pass_rate_threshold,
                      r.status, r.case_total, r.pass_count, r.fail_count,
                      r.environment_name, r.results_json
               FROM plan_triggers pt
               JOIN test_plans tp ON tp.id = pt.plan_id
               JOIN runs r ON r.id = pt.run_id
               WHERE pt.run_id = ?
               ORDER BY pt.created_at DESC LIMIT 1""",
            (run_id,),
        ).fetchone()
    if not row or row["notified_at"]:
        return
    channel = row["notify_channel"] or "none"
    if channel == "none" or not row["notify_webhook_ciphertext"]:
        return
    case_total = int(row["case_total"] or 0)
    pass_count = int(row["pass_count"] or 0)
    fail_count = int(row["fail_count"] or 0)
    pass_rate = round(pass_count * 100.0 / case_total, 1) if case_total > 0 else 0.0
    threshold = int(row["pass_rate_threshold"] if row["pass_rate_threshold"] is not None else 100)
    gate_passed = row["status"] != "error" and case_total > 0 and pass_rate >= threshold
    if row["notify_on"] == "failure" and gate_passed:
        return
    try:
        results = json.loads(row["results_json"] or "[]")
    except (TypeError, ValueError):
        results = []
    first_failure = _first_failure_summary(results if isinstance(results, list) else [])
    try:
        webhook_url = decrypt_secret(row["notify_webhook_ciphertext"])
        payload = build_notification_payload(
            channel,
            plan_name=row["plan_name"],
            environment_name=row["environment_name"],
            run_id=run_id,
            status=row["status"],
            pass_count=pass_count,
            fail_count=fail_count,
            case_total=case_total,
            pass_rate=pass_rate,
            gate_passed=gate_passed,
            gate_threshold=threshold,
            first_failure=first_failure,
            trigger_type=row["trigger_type"],
        )
        send_webhook(webhook_url, payload)
        with rt.db() as connection:
            connection.execute(
                "UPDATE plan_triggers SET notified_at=?, notify_error=NULL WHERE id=?",
                (rt.now(), row["trigger_id"]),
            )
    except Exception as exc:
        with rt.db() as connection:
            connection.execute(
                "UPDATE plan_triggers SET notify_error=? WHERE id=?",
                (str(exc)[:300], row["trigger_id"]),
            )

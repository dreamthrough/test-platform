"""Failure root-cause diagnosis, safe case patch generation, and human-in-the-loop self-healing."""
from __future__ import annotations

import copy
import json
import uuid
from typing import Any

from fastapi import BackgroundTasks, HTTPException

from ..ai_connection import AiConnection
from ..pytest_harness.assertions import validate_assertions_payload
from ..routers.cases import case_wire
from ..routers.providers import resolve_ai_connection
from ..runtime import rt
from .execution import (
    RunPreparationError,
    attach_run_definitions,
    finalize_run_environment,
    prepare_run_environment,
    run_wire,
)
from .openapi import decode_endpoint, sample_value, sanitize
from .queue import enqueue_job, worker_mode
from .secrets import save_environment_secrets
from ..environment_login import TOKEN_VARIABLE

SAFE_PATCH_FIELDS = {"path", "query", "pathValues", "headers", "body", "expectedStatus", "assertions"}


def _case_snapshot(case: dict[str, Any]) -> dict[str, Any]:
    return {field: case.get(field) for field in sorted(SAFE_PATCH_FIELDS)}


def _apply_patch_preview(before: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    after = copy.deepcopy(before)
    for key, value in patch.items():
        if key in SAFE_PATCH_FIELDS:
            after[key] = copy.deepcopy(value)
    return after


def _diagnose_single_failure(
    result: dict[str, Any],
    case: dict[str, Any],
    endpoint: dict[str, Any] | None,
) -> dict[str, Any]:
    """Deterministic failure diagnosis producing classification, reasoning, and safe patch."""
    actual_status = result.get("actualStatus")
    expected_status = int(case.get("expectedStatus", 200))
    message = str(result.get("message") or result.get("responseMessage") or "")
    missing_fields = [str(f) for f in (result.get("missingFields") or []) if f]
    assertion_results = [r for r in (result.get("assertionResults") or []) if isinstance(r, dict)]
    failed_assertions = [r for r in assertion_results if not r.get("passed")]

    # 1. Network / 5xx server failure -> service_bug (never mutate case to hide 500s!)
    if actual_status is None or (isinstance(actual_status, int) and actual_status >= 500):
        is_5xx = isinstance(actual_status, int) and actual_status >= 500
        return {
            "classification": "service_bug" if is_5xx else "env_issue",
            "confidence": "high",
            "summary": f"服务端返回 HTTP {actual_status}，疑似接口内部异常" if is_5xx else "请求未能送达目标服务，疑似环境或网络异常",
            "reasoning": f"错误信息：{message or '未知异常'}。此类问题属于后端服务或测试环境故障，不应通过修改用例预期来掩盖。",
            "patch": {},
        }

    # 2. Auth failures (401/403) when case expected 2xx -> env_issue
    if actual_status in (401, 403) and 200 <= expected_status < 300:
        return {
            "classification": "env_issue",
            "confidence": "high",
            "summary": f"认证/鉴权失败（HTTP {actual_status}），请检查环境 Token 或账号权限",
            "reasoning": f"用例预期 HTTP {expected_status}，实际返回 {actual_status}（{message or '未授权'}）。建议在「测试环境」刷新凭据或检查账号角色权限。",
            "patch": {},
        }

    patch: dict[str, Any] = {}
    reasons: list[str] = []

    # 3. Missing required fields or OpenAPI contract drift on request body
    if missing_fields or actual_status in (400, 422):
        body_schema = (endpoint.get("body") or {}).get("schema") if endpoint else None
        if isinstance(body_schema, dict) and isinstance(body_schema.get("properties"), dict):
            current_body = copy.deepcopy(case.get("body")) if isinstance(case.get("body"), dict) else {}
            req_fields = set(body_schema.get("required") or [])
            added_fields: list[str] = []
            for field_name in sorted(req_fields | set(missing_fields)):
                clean_name = field_name.split(".")[-1]
                if clean_name in body_schema["properties"] and (clean_name not in current_body or current_body[clean_name] in (None, "")):
                    current_body[clean_name] = sample_value(body_schema["properties"][clean_name])
                    added_fields.append(clean_name)
            if added_fields:
                patch["body"] = current_body
                reasons.append(f"根据最新 OpenAPI Schema 补齐请求体必填字段：{', '.join(added_fields)}")

    # 4. Status code drift where actual status is a documented 2xx/expected response in OpenAPI
    if actual_status != expected_status and endpoint:
        documented_codes = set((endpoint.get("responses") or {}).keys())
        if str(actual_status) in documented_codes and 200 <= actual_status < 300 and 200 <= expected_status < 300:
            patch["expectedStatus"] = int(actual_status)
            reasons.append(f"接口文档已声明 HTTP {actual_status} 为有效成功状态码（原用例预期 {expected_status}）")

    # 5. Custom assertion drift (HTTP & business code passed, only JSONPath eq assertion changed)
    if actual_status == expected_status and failed_assertions and case.get("assertions"):
        updated_assertions = copy.deepcopy(case["assertions"])
        changed_rules = 0
        for failed_item in failed_assertions:
            if failed_item.get("type") == "jsonpath" and failed_item.get("operator") == "eq" and failed_item.get("actual") is not None:
                for rule in updated_assertions:
                    if rule.get("type") == "jsonpath" and rule.get("target") == failed_item.get("target") and rule.get("operator") == "eq":
                        old_val = rule.get("expected")
                        rule["expected"] = failed_item["actual"]
                        changed_rules += 1
                        reasons.append(f"JSONPath({rule['target']}) 返回值由 {old_val!r} 变更为 {failed_item['actual']!r}")
                        break
        if changed_rules:
            patch["assertions"] = updated_assertions

    if patch:
        return {
            "classification": "stale_case",
            "confidence": "high" if "body" in patch or "expectedStatus" in patch else "medium",
            "summary": "检测到接口契约或断言预期变化，已生成用例修复补丁",
            "reasoning": "；".join(reasons),
            "patch": patch,
        }

    # 6. Default fallback: likely a real business/functional regression
    return {
        "classification": "service_bug",
        "confidence": "medium",
        "summary": f"用例断言未通过（HTTP {actual_status}，预期 {expected_status}），建议排查接口逻辑",
        "reasoning": f"失败详情：{message or '响应不符合预期'}。未检测到可安全自动修复的用例契约漂移，疑似接口业务缺陷。",
        "patch": {},
    }


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _sanitize_ai_patch(raw_patch: Any) -> dict[str, Any]:
    if not isinstance(raw_patch, dict):
        return {}
    safe: dict[str, Any] = {}
    for key, value in raw_patch.items():
        if key not in SAFE_PATCH_FIELDS:
            continue
        if key == "expectedStatus":
            try:
                code = int(value)
                if 100 <= code <= 599:
                    safe[key] = code
            except (TypeError, ValueError):
                continue
        elif key == "assertions":
            try:
                safe[key] = validate_assertions_payload(value)
            except ValueError:
                continue
        elif key in {"query", "pathValues", "headers"}:
            if isinstance(value, dict):
                safe[key] = value
        elif key == "path":
            if isinstance(value, str) and value.strip().startswith("/"):
                safe[key] = value.strip()
        elif key == "body":
            safe[key] = value
    return safe


def _refine_with_ai(
    ai_conn: AiConnection,
    result: dict[str, Any],
    case: dict[str, Any],
    endpoint: dict[str, Any] | None,
    baseline: dict[str, Any],
) -> dict[str, Any]:
    """Use configured LLM to refine root-cause analysis and safe patch under strict guardrails."""
    actual_status = result.get("actualStatus")
    if actual_status is None or (isinstance(actual_status, int) and actual_status >= 500):
        # Hard guardrail: never ask AI to patch away a 5xx crash or network failure.
        return baseline

    prompt_payload = sanitize({
        "instruction": (
            "你是资深接口测试自动化专家。请根据失败执行证据、测试用例定义和最新 OpenAPI 契约判断根因，"
            "仅输出一个 JSON 对象，包含字段：classification ('stale_case'|'service_bug'|'env_issue')、"
            "confidence ('high'|'medium'|'low')、summary (一句话中文结论)、reasoning (中文根因说明)、"
            "patch (仅当 classification='stale_case' 时可包含 path/query/pathValues/headers/body/expectedStatus/assertions 子集，否则必须为 {})。"
            "严禁通过修改用例掩盖接口业务缺陷。"
        ),
        "failure": {
            "actualStatus": result.get("actualStatus"),
            "expectedStatus": result.get("expectedStatus"),
            "actualBusinessCode": result.get("actualBusinessCode"),
            "expectedBusinessCodes": result.get("expectedBusinessCodes"),
            "message": result.get("message"),
            "responseMessage": result.get("responseMessage"),
            "missingFields": result.get("missingFields"),
            "fieldErrors": result.get("fieldErrors"),
            "assertionResults": result.get("assertionResults"),
            "responsePreview": result.get("responsePreview"),
        },
        "case": _case_snapshot(case),
        "endpointContract": {
            "method": endpoint.get("method"),
            "path": endpoint.get("path"),
            "params": endpoint.get("params"),
            "body": endpoint.get("body"),
            "responses": list((endpoint.get("responses") or {}).keys()),
        } if endpoint else None,
        "baselineRuleDiagnosis": baseline,
    })
    try:
        raw_reply = rt.complete(ai_conn, json.dumps(prompt_payload, ensure_ascii=False))
        parsed = _extract_json_object(raw_reply)
        if not parsed:
            return baseline
        classification = str(parsed.get("classification") or baseline["classification"])
        if classification not in {"stale_case", "service_bug", "env_issue"}:
            classification = baseline["classification"]
        confidence = str(parsed.get("confidence") or baseline["confidence"])
        if confidence not in {"high", "medium", "low"}:
            confidence = baseline["confidence"]
        summary = str(parsed.get("summary") or "").strip()[:240] or baseline["summary"]
        reasoning = str(parsed.get("reasoning") or "").strip()[:1200] or baseline["reasoning"]
        patch = _sanitize_ai_patch(parsed.get("patch")) if classification == "stale_case" else {}
        return {
            "classification": classification,
            "confidence": confidence,
            "summary": summary,
            "reasoning": f"[AI 增强诊断] {reasoning}",
            "patch": patch,
        }
    except Exception:
        return baseline


def proposal_wire(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "projectId": row["project_id"],
        "runId": row["run_id"],
        "caseId": row["case_id"],
        "caseName": row["case_name"],
        "classification": row["classification"],
        "confidence": row["confidence"],
        "summary": row["summary"],
        "reasoning": row["reasoning"],
        "patch": json.loads(row["patch_json"] or "{}"),
        "before": json.loads(row["before_json"] or "{}"),
        "after": json.loads(row["after_json"] or "{}"),
        "status": row["status"],
        "verificationRunId": row["verification_run_id"],
        "createdBy": row["created_by"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def diagnose_run(
    run_id: str,
    project_id: str,
    *,
    user_id: str | None = None,
    use_ai: bool = True,
    llm: AiConnection | None = None,
) -> list[dict[str, Any]]:
    """Analyze failed cases in a completed run and persist structured healing proposals."""
    targets: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]] = []
    ai_conn: AiConnection | None = None
    with rt.db() as connection:
        run_row = connection.execute(
            "SELECT * FROM runs WHERE id=? AND project_id=?",
            (run_id, project_id),
        ).fetchone()
        if not run_row:
            raise HTTPException(404, "执行记录不存在")
        if run_row["status"] in {"queued", "running"}:
            raise HTTPException(409, "执行尚未完成，请等待结束后再诊断")
        try:
            results = json.loads(run_row["results_json"] or "[]")
        except (TypeError, ValueError):
            results = []

        failed_results = [
            item for item in results
            if isinstance(item, dict) and item.get("outcome") in ("failed", "error") and item.get("id")
        ]
        if not failed_results:
            return []

        if use_ai:
            try:
                ai_conn = resolve_ai_connection(connection, project_id, llm)
            except HTTPException:
                ai_conn = None

        for result in failed_results[:20]:
            case_id = str(result["id"])
            case_row = connection.execute(
                "SELECT * FROM cases WHERE id=? AND project_id=?",
                (case_id, project_id),
            ).fetchone()
            if not case_row:
                continue
            case = case_wire(case_row)
            if case["method"] == "FLOW":
                endpoint = None
            else:
                ep_row = None
                if case.get("endpointId"):
                    ep_row = connection.execute(
                        "SELECT * FROM endpoints WHERE id=? AND project_id=?",
                        (case["endpointId"], project_id),
                    ).fetchone()
                if not ep_row:
                    ep_row = connection.execute(
                        "SELECT * FROM endpoints WHERE project_id=? AND method=? AND path=? LIMIT 1",
                        (project_id, case["method"], case["path"].partition("?")[0]),
                    ).fetchone()
                endpoint = decode_endpoint(ep_row) if ep_row else None
            targets.append((result, case, endpoint))

    computed: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for result, case, endpoint in targets:
        diagnosis = _diagnose_single_failure(result, case, endpoint)
        if ai_conn is not None and case["method"] != "FLOW":
            diagnosis = _refine_with_ai(ai_conn, result, case, endpoint, diagnosis)
        computed.append((case, diagnosis))

    proposals: list[dict[str, Any]] = []
    now_str = rt.now()
    with rt.db() as connection:
        for case, diagnosis in computed:
            case_id = case["id"]
            before = _case_snapshot(case)
            patch = {k: v for k, v in (diagnosis.get("patch") or {}).items() if k in SAFE_PATCH_FIELDS}
            after = _apply_patch_preview(before, patch)

            existing = connection.execute(
                "SELECT id FROM healing_proposals WHERE run_id=? AND case_id=? AND project_id=? AND status='pending'",
                (run_id, case_id, project_id),
            ).fetchone()
            if existing:
                proposal_id = existing["id"]
                connection.execute(
                    """UPDATE healing_proposals
                       SET classification=?, confidence=?, summary=?, reasoning=?,
                           patch_json=?, before_json=?, after_json=?, updated_at=?
                       WHERE id=?""",
                    (
                        diagnosis["classification"],
                        diagnosis["confidence"],
                        diagnosis["summary"],
                        diagnosis["reasoning"],
                        json.dumps(patch, ensure_ascii=False),
                        json.dumps(before, ensure_ascii=False),
                        json.dumps(after, ensure_ascii=False),
                        now_str,
                        proposal_id,
                    ),
                )
            else:
                proposal_id = uuid.uuid4().hex[:12]
                connection.execute(
                    """INSERT INTO healing_proposals
                       (id, project_id, run_id, case_id, case_name, classification, confidence,
                        summary, reasoning, patch_json, before_json, after_json, status,
                        created_by, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
                    (
                        proposal_id,
                        project_id,
                        run_id,
                        case_id,
                        case["name"],
                        diagnosis["classification"],
                        diagnosis["confidence"],
                        diagnosis["summary"],
                        diagnosis["reasoning"],
                        json.dumps(patch, ensure_ascii=False),
                        json.dumps(before, ensure_ascii=False),
                        json.dumps(after, ensure_ascii=False),
                        user_id,
                        now_str,
                        now_str,
                    ),
                )
            row = connection.execute("SELECT * FROM healing_proposals WHERE id=?", (proposal_id,)).fetchone()
            proposals.append(proposal_wire(row))
    return proposals


def list_proposals(project_id: str, *, run_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    capped = max(1, min(100, limit))
    with rt.db() as connection:
        if run_id:
            rows = connection.execute(
                """SELECT * FROM healing_proposals
                   WHERE project_id=? AND run_id=?
                   ORDER BY created_at DESC, id DESC LIMIT ?""",
                (project_id, run_id, capped),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT * FROM healing_proposals
                   WHERE project_id=?
                   ORDER BY created_at DESC, id DESC LIMIT ?""",
                (project_id, capped),
            ).fetchall()

        # Refresh `applied` proposals whose verification run has completed with status='passed'
        items: list[dict[str, Any]] = []
        for row in rows:
            data = proposal_wire(row)
            if data["status"] == "applied" and data["verificationRunId"]:
                vrun = connection.execute(
                    "SELECT status FROM runs WHERE id=? AND project_id=?",
                    (data["verificationRunId"], project_id),
                ).fetchone()
                if vrun and vrun["status"] == "passed":
                    connection.execute(
                        "UPDATE healing_proposals SET status='verified', updated_at=? WHERE id=?",
                        (rt.now(), data["id"]),
                    )
                    data["status"] = "verified"
            items.append(data)
    return items


def apply_proposal(
    proposal_id: str,
    project_id: str,
    *,
    user_id: str | None = None,
    run_verification: bool = True,
    environment_id: str | None = None,
    background_tasks: BackgroundTasks | None = None,
) -> dict[str, Any]:
    """Apply an approved healing patch to the target case and optionally launch a verification run."""
    with rt.db() as connection:
        proposal = connection.execute(
            "SELECT * FROM healing_proposals WHERE id=? AND project_id=?",
            (proposal_id, project_id),
        ).fetchone()
        if not proposal:
            raise HTTPException(404, "修复建议不存在")
        if proposal["status"] in {"rejected"}:
            raise HTTPException(409, "该修复建议已被忽略")
        patch = json.loads(proposal["patch_json"] or "{}")
        if not patch:
            raise HTTPException(400, "该诊断结论不包含可应用的用例补丁")

        case_row = connection.execute(
            "SELECT * FROM cases WHERE id=? AND project_id=?",
            (proposal["case_id"], project_id),
        ).fetchone()
        if not case_row:
            raise HTTPException(404, "目标测试用例已不存在")

        assignments: list[str] = []
        values: list[Any] = []
        if "path" in patch:
            assignments.append("path=?")
            values.append(str(patch["path"]).strip())
        if "expectedStatus" in patch:
            assignments.append("expected_status=?")
            values.append(int(patch["expectedStatus"]))
        for field, col in (
            ("query", "query_json"),
            ("pathValues", "path_values_json"),
            ("headers", "headers_json"),
            ("body", "body_json"),
        ):
            if field in patch:
                assignments.append(f"{col}=?")
                values.append(None if field == "body" and patch[field] is None else json.dumps(patch[field], ensure_ascii=False))
        if "assertions" in patch:
            normalized = validate_assertions_payload(patch["assertions"])
            assignments.append("assertions_json=?")
            values.append(json.dumps(normalized, ensure_ascii=False))

        now_str = rt.now()
        connection.execute(
            f"UPDATE cases SET {','.join(assignments)}, updated_at=? WHERE id=? AND project_id=?",
            (*values, now_str, proposal["case_id"], project_id),
        )
        updated_case_row = connection.execute(
            "SELECT * FROM cases WHERE id=? AND project_id=?",
            (proposal["case_id"], project_id),
        ).fetchone()
        updated_case = case_wire(updated_case_row)

        if not run_verification:
            connection.execute(
                "UPDATE healing_proposals SET status='applied', updated_at=? WHERE id=?",
                (now_str, proposal_id),
            )
            refreshed = connection.execute("SELECT * FROM healing_proposals WHERE id=?", (proposal_id,)).fetchone()
            return {"proposal": proposal_wire(refreshed), "case": updated_case, "verificationRun": None}

        # Resolve environment for verification run (explicit -> case env -> original run env -> active env)
        env = None
        if environment_id:
            env = connection.execute(
                "SELECT * FROM environments WHERE id=? AND project_id=?",
                (environment_id, project_id),
            ).fetchone()
        if not env and updated_case_row["environment_id"]:
            env = connection.execute(
                "SELECT * FROM environments WHERE id=? AND project_id=?",
                (updated_case_row["environment_id"], project_id),
            ).fetchone()
        if not env:
            orig_run = connection.execute(
                "SELECT environment_name FROM runs WHERE id=? AND project_id=?",
                (proposal["run_id"], project_id),
            ).fetchone()
            if orig_run:
                env = connection.execute(
                    "SELECT * FROM environments WHERE project_id=? AND name=? LIMIT 1",
                    (project_id, orig_run["environment_name"]),
                ).fetchone()
        if not env:
            env = connection.execute(
                "SELECT * FROM environments WHERE project_id=? AND is_active=1",
                (project_id,),
            ).fetchone()
        if not env or not env["base_url"]:
            connection.execute(
                "UPDATE healing_proposals SET status='applied', updated_at=? WHERE id=?",
                (now_str, proposal_id),
            )
            refreshed = connection.execute("SELECT * FROM healing_proposals WHERE id=?", (proposal_id,)).fetchone()
            return {"proposal": proposal_wire(refreshed), "case": updated_case, "verificationRun": None}

        cases = [updated_case]
        attach_run_definitions(connection, cases, {updated_case["id"]: updated_case_row})
        try:
            prepared = prepare_run_environment(connection, env, cases)
        except RunPreparationError as error:
            raise HTTPException(error.status_code, error.detail) from None

    try:
        env_payload, token = finalize_run_environment(prepared)
    except RunPreparationError as error:
        raise HTTPException(error.status_code, error.detail) from None

    verify_run_id = uuid.uuid4().hex[:12]
    now_str = rt.now()
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if prepared.needs_login and prepared.has_stored_secrets and token:
            save_environment_secrets(
                connection, env["id"], secret_variables={TOKEN_VARIABLE: token}, updated_by=user_id
            )
        context_json = (
            json.dumps(env_payload["execution_context"], ensure_ascii=False)
            if env_payload.get("execution_context")
            else None
        )
        connection.execute(
            """INSERT INTO runs
               (id, project_id, created_by, status, case_total, environment_name, started_at, name, kind, skipped_count, context_json)
               VALUES (?, ?, ?, 'queued', 1, ?, ?, ?, 'cases', 0, ?)""",
            (verify_run_id, project_id, user_id, env["name"], now_str, f"自愈复测 · {updated_case['name']}", context_json),
        )
        connection.execute(
            """UPDATE healing_proposals
               SET status='applied', verification_run_id=?, updated_at=?
               WHERE id=? AND project_id=?""",
            (verify_run_id, now_str, proposal_id, project_id),
        )
        external = worker_mode() == "external"
        if external:
            enqueue_job(
                connection,
                project_id=project_id,
                environment_id=env["id"],
                run_id=verify_run_id,
                env_payload=env_payload,
                cases=cases,
            )

    if not external:
        if background_tasks is not None:
            background_tasks.add_task(rt.run_pytest, verify_run_id, env_payload, cases)
        else:
            rt.run_pytest(verify_run_id, env_payload, cases)

    with rt.db() as connection:
        refreshed = connection.execute("SELECT * FROM healing_proposals WHERE id=?", (proposal_id,)).fetchone()
        run_row = connection.execute("SELECT * FROM runs WHERE id=?", (verify_run_id,)).fetchone()
    return {
        "proposal": proposal_wire(refreshed),
        "case": updated_case,
        "verificationRun": run_wire(run_row) if run_row else None,
    }


def reject_proposal(proposal_id: str, project_id: str) -> dict[str, Any]:
    with rt.db() as connection:
        row = connection.execute(
            "SELECT id FROM healing_proposals WHERE id=? AND project_id=?",
            (proposal_id, project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "修复建议不存在")
        connection.execute(
            "UPDATE healing_proposals SET status='rejected', updated_at=? WHERE id=? AND project_id=?",
            (rt.now(), proposal_id, project_id),
        )
        updated = connection.execute("SELECT * FROM healing_proposals WHERE id=?", (proposal_id,)).fetchone()
    return proposal_wire(updated)

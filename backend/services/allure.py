"""Allure result/report lifecycle and pytest harness execution service."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import agent_tasks as tasks
from ..runtime import rt
from .openapi import sanitize

ROOT = Path(__file__).resolve().parents[2]
HARNESS_DIR = Path(__file__).resolve().parents[1] / "pytest_harness"
ALLURE_RESULTS_DIR_NAME = "allure-results"
ALLURE_REPORT_DIR_NAME = "allure-report"
ALLURE_REPORT_TIMEOUT = 90
ALLURE_BACKFILL_LOCK = threading.Lock()


def allure_results_dir(run_id: str) -> Path:
    return rt.LOCAL_DIR / "runs" / run_id / ALLURE_RESULTS_DIR_NAME


def allure_report_dir(run_id: str) -> Path:
    return rt.LOCAL_DIR / "runs" / run_id / ALLURE_REPORT_DIR_NAME


def allure_report_url(run_id: str) -> str:
    return f"/api/runs/{run_id}/allure/"


def allure_command() -> str | None:
    configured = os.environ.get("ALLURE_COMMAND")
    candidates = [configured] if configured else []
    candidates.extend([
        str(ROOT / "node_modules" / ".bin" / "allure.cmd"),
        str(ROOT / "node_modules" / ".bin" / "allure"),
        shutil.which("allure"),
        shutil.which("allure.cmd"),
    ])
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        if candidate.lower().endswith((".cmd", ".bat", ".exe")) or os.access(candidate, os.X_OK):
            return candidate
    return None


def set_allure_status(run_id: str, status: str, error: str | None = None) -> None:
    with rt.db() as connection:
        connection.execute("UPDATE runs SET allure_status=?,allure_error=? WHERE id=?",
                           (status, error[:1000] if error else None, run_id))


def generate_allure_report(run_id: str) -> tuple[str, str | None]:
    """Turn the per-run Allure result files into a browser-readable report.

    Allure is an optional presentation layer: a failed/missing CLI must not erase
    the SQLite report that the Agent uses for diagnostics.
    """
    results = allure_results_dir(run_id)
    output = allure_report_dir(run_id)
    output.parent.mkdir(parents=True, exist_ok=True)
    command = allure_command()
    if not command:
        return "unavailable", "未找到 Allure 命令行工具，请安装 npm 依赖或设置 ALLURE_COMMAND"
    if not results.is_dir() or not any(results.iterdir()):
        return "unavailable", "本次执行没有生成 Allure 原始结果"
    try:
        completed = subprocess.run(
            [command, "generate", str(results), "--clean", "--output", str(output)],
            cwd=ROOT,
            env={**os.environ, "ALLURE_NO_ANALYTICS": "1"},
            text=True,
            capture_output=True,
            timeout=ALLURE_REPORT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return "error", f"Allure 报告生成失败：{type(error).__name__}"
    if completed.returncode != 0 or not (output / "index.html").is_file():
        detail = (completed.stderr or completed.stdout or "命令返回非 0").strip()
        return "error", f"Allure 报告生成失败：{detail[-800:]}"
    return "ready", None


def _json_timestamp_ms(value: Any) -> int | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _duration_ms(value: Any) -> int:
    try:
        return max(0, int(round(float(value))))
    except (TypeError, ValueError):
        return 0


def _allocate_durations(items: list[dict[str, Any]], total_ms: int) -> list[int]:
    if not items:
        return []
    total_ms = max(1, total_ms)
    raw = [_duration_ms(item.get("durationMs")) for item in items]
    if sum(raw) <= 0:
        raw = [max(1, total_ms // len(items))] * len(items)
    if sum(raw) > total_ms:
        factor = total_ms / sum(raw)
        raw = [max(1, int(round(value * factor))) for value in raw]
    return raw


def _allure_status_for(result: dict[str, Any]) -> str:
    outcome = str(result.get("outcome") or "").lower()
    if outcome in {"passed", "failed", "error", "skipped"}:
        return {"passed": "passed", "failed": "failed", "error": "broken", "skipped": "skipped"}[outcome]
    steps = [item for item in (result.get("steps") or []) if isinstance(item, dict)]
    statuses = [_allure_status_for(item) for item in steps]
    if "broken" in statuses:
        return "broken"
    if "failed" in statuses:
        return "failed"
    if statuses and all(status == "skipped" for status in statuses):
        return "skipped"
    return "passed"


def _allure_status_details(result: dict[str, Any]) -> dict[str, Any]:
    parts: list[str] = []
    if result.get("message"):
        parts.append(str(result["message"]))
    if result.get("responseMessage") and str(result["responseMessage"]) not in parts:
        parts.append(f"接口返回：{result['responseMessage']}")
    if result.get("missingFields"):
        parts.append("缺少必填字段：" + "、".join(str(field) for field in result["missingFields"]))
    field_errors = []
    for item in result.get("fieldErrors") or []:
        if isinstance(item, dict):
            field_errors.append(f"{item.get('field', '字段')}：{item.get('message', '校验失败')}")
    if field_errors:
        parts.append("；".join(field_errors))
    return {"message": "；".join(parts)[:2000]} if parts else {}


def _allure_attachment(directory: Path, name: str, payload: Any) -> dict[str, Any]:
    filename = f"{uuid.uuid4().hex}-attachment.json"
    (directory / filename).write_text(
        json.dumps(sanitize(payload), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"name": name, "source": filename, "type": "application/json"}


def _allure_step(step: dict[str, Any], directory: Path, start_ms: int, duration_ms: int) -> dict[str, Any]:
    status = _allure_status_for(step)
    name = str(step.get("name") or "步骤")
    method, path = step.get("method"), step.get("path")
    if method and path and method != "FLOW":
        name = f"{name} · {method} {path}"
    duration_ms = max(1, duration_ms)
    nested_raw = [item for item in (step.get("steps") or []) if isinstance(item, dict)]
    nested_steps = []
    if nested_raw:
        cursor = start_ms
        for item, item_duration in zip(nested_raw, _allocate_durations(nested_raw, duration_ms)):
            nested_steps.append(_allure_step(item, directory, cursor, item_duration))
            cursor += item_duration
    return {
        "name": name,
        "status": status,
        "stage": "finished",
        "statusDetails": _allure_status_details(step),
        "steps": nested_steps,
        "attachments": [_allure_attachment(directory, "步骤详情（已脱敏）", step)],
        "parameters": [],
        "start": start_ms,
        "stop": start_ms + duration_ms,
    }


def _allure_case_result(run_id: str, row, result: dict[str, Any], index: int,
                        start_ms: int, duration_ms: int, directory: Path) -> dict[str, Any]:
    status = _allure_status_for(result)
    method = str(result.get("method") or "")
    path = str(result.get("path") or "")
    case_id = str(result.get("id") or "")
    name = str(result.get("name") or (f"{method} {path}".strip()) or f"用例 {index + 1}")
    duration_ms = max(1, duration_ms)
    raw_steps = [item for item in (result.get("steps") or []) if isinstance(item, dict)]
    if not raw_steps and method:
        raw_steps = [{
            "name": f"{method} {path}".strip(),
            "outcome": result.get("outcome", status),
            "durationMs": duration_ms,
            "actualStatus": result.get("actualStatus"),
            "expectedStatus": result.get("expectedStatus"),
            "message": result.get("message"),
            "responseMessage": result.get("responseMessage"),
            "missingFields": result.get("missingFields"),
            "fieldErrors": result.get("fieldErrors"),
        }]
    steps = []
    if raw_steps:
        cursor = start_ms
        for item, item_duration in zip(raw_steps, _allocate_durations(raw_steps, duration_ms)):
            steps.append(_allure_step(item, directory, cursor, item_duration))
            cursor += item_duration
    attachments = [_allure_attachment(directory, "执行详情（已脱敏）", result)]
    if result.get("responsePreview") is not None:
        attachments.append(_allure_attachment(directory, "响应预览（已脱敏）", result["responsePreview"]))
    history_source = case_id or f"{method} {path}".strip() or name
    history_id = hashlib.sha1(history_source.encode("utf-8")).hexdigest()
    test_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"api-test-agent/{run_id}/{index}/{history_id}"))
    labels = [
        {"name": "suite", "value": str(row["name"] or "测试执行")},
        {"name": "feature", "value": "接口自动化"},
        {"name": "story", "value": "业务流" if method == "FLOW" else "接口用例"},
        {"name": "framework", "value": "pytest"},
        {"name": "language", "value": "python"},
    ]
    if method:
        labels.append({"name": "tag", "value": method})
    if method == "FLOW":
        labels.append({"name": "tag", "value": "业务流"})
    return {
        "name": name,
        "status": status,
        "statusDetails": _allure_status_details(result),
        "stage": "finished",
        "description": f"执行环境：{row['environment_name']}\n根据工作台保存的脱敏执行结果重建。",
        "steps": steps,
        "attachments": attachments,
        "parameters": [{"name": "caseId", "value": case_id}] if case_id else [],
        "start": start_ms,
        "stop": start_ms + duration_ms,
        "uuid": test_uuid,
        "historyId": history_id,
        "testCaseId": history_id,
        "fullName": f"{method} {path}".strip() or name,
        "labels": labels,
    }


def write_allure_metadata(run_id: str, run_name: str, environment_name: str, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    env_value = str(environment_name or "").replace("\n", " ").replace("\\", "\\\\")
    (directory / "environment.properties").write_text(
        f"RunId={run_id}\nEnvironment={env_value}\n", encoding="utf-8"
    )
    executor = {"name": "测试Agent", "type": "api-test-agent", "buildName": str(run_name or run_id)}
    (directory / "executor.json").write_text(json.dumps(executor, ensure_ascii=False), encoding="utf-8")


def write_allure_results_from_history(run_id: str, row, results: list[dict[str, Any]], directory: Path) -> None:
    cases = [item for item in results if isinstance(item, dict)]
    if not cases:
        return
    started_ms = _json_timestamp_ms(row["started_at"]) or int(datetime.now(timezone.utc).timestamp() * 1000)
    finished_ms = _json_timestamp_ms(row["finished_at"]) or started_ms
    total_ms = max(1, finished_ms - started_ms)
    raw_durations = [_duration_ms(item.get("durationMs")) for item in cases]
    if sum(raw_durations) <= 0:
        raw_durations = [max(1, total_ms // len(cases))] * len(cases)
    if sum(raw_durations) > total_ms:
        factor = total_ms / sum(raw_durations)
        raw_durations = [max(1, int(round(value * factor))) for value in raw_durations]
    cursor = started_ms
    for index, (case, duration) in enumerate(zip(cases, raw_durations)):
        duration = max(1, duration)
        payload = _allure_case_result(run_id, row, case, index, cursor, duration, directory)
        (directory / f"{payload['uuid']}-result.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        cursor += duration
    write_allure_metadata(run_id, str(row["name"] or ""), str(row["environment_name"] or ""), directory)


def backfill_allure_report(run_id: str, row=None) -> tuple[str, str | None]:
    if row is None:
        with rt.db() as connection:
            row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        return "unavailable", "执行记录不存在"
    with ALLURE_BACKFILL_LOCK:
        if (allure_report_dir(run_id) / "index.html").is_file():
            return "ready", None
        results_dir = allure_results_dir(run_id)
        has_raw_results = results_dir.is_dir() and any(results_dir.glob("*-result.json"))
        if not has_raw_results:
            try:
                results = json.loads(row["results_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                results = []
            if not isinstance(results, list) or not results:
                error = "该执行记录没有可用于生成 Allure 报告的用例结果"
                set_allure_status(run_id, "unavailable", error)
                return "unavailable", error
            if results_dir.exists():
                shutil.rmtree(results_dir, ignore_errors=True)
            results_dir.mkdir(parents=True, exist_ok=True)
            write_allure_results_from_history(run_id, row, results, results_dir)
        status, error = generate_allure_report(run_id)
        set_allure_status(run_id, status, error)
        return status, error


def maybe_backfill_allure(run_id: str, row) -> None:
    if not row or row["status"] in {"queued", "running"}:
        return
    if (allure_report_dir(run_id) / "index.html").is_file():
        return
    try:
        stored = row["allure_status"]
    except (IndexError, KeyError):
        stored = "pending"
    if stored not in {None, "", "pending"}:
        return
    try:
        backfill_allure_report(run_id, row)
    except Exception as error:
        set_allure_status(run_id, "error", f"Allure 报告重建失败：{type(error).__name__}: {str(error)[:400]}")


def allure_report_info(run_id: str, row=None) -> dict[str, Any]:
    report_exists = (allure_report_dir(run_id) / "index.html").is_file()
    stored = None
    error = None
    if row is not None:
        try:
            stored, error = row["allure_status"], row["allure_error"]
        except (IndexError, KeyError):
            stored = None
    if report_exists:
        status = "ready"
        error = None
    elif stored in {"running", "pending", "error", "unavailable"}:
        status = stored
    else:
        status = "unavailable"
    return {"allureUrl": allure_report_url(run_id) if report_exists else None,
            "allureStatus": status, "allureError": error}


def run_pytest(run_id: str, env: dict[str, Any], cases: list[dict[str, Any]]) -> None:
    result_dir = rt.LOCAL_DIR / "runs" / run_id
    result_dir.mkdir(parents=True, exist_ok=True)
    cases_path = result_dir / "cases.json"
    results_path = result_dir / "results.json"
    allure_dir = allure_results_dir(run_id)
    if allure_dir.exists():
        shutil.rmtree(allure_dir, ignore_errors=True)
    allure_dir.mkdir(parents=True, exist_ok=True)
    cases_path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
    process_env = os.environ.copy()
    process_env.pop('AGENT_CHECKPOINT_PATH', None)
    process_env.pop('AGENT_SETUP_STEPS_JSON', None)
    process_env.pop('AGENT_TEARDOWN_STEPS_JSON', None)
    if env.get('recovery_policy'):
        process_env['AGENT_CHECKPOINT_PATH'] = str(result_dir / 'progress.jsonl')
    if env.get('setup_steps'):
        process_env['AGENT_SETUP_STEPS_JSON'] = json.dumps(env['setup_steps'], ensure_ascii=False)
    if env.get('teardown_steps'):
        process_env['AGENT_TEARDOWN_STEPS_JSON'] = json.dumps(env['teardown_steps'], ensure_ascii=False)
    process_env.update({
        "AGENT_CASES_PATH": str(cases_path), "AGENT_RESULTS_PATH": str(results_path),
        "ALLURE_RESULTS_DIR": str(allure_dir),
        "INTERFACE_TEST_DATA_DIR": str(rt.LOCAL_DIR),
        "AGENT_BASE_URL": env["base_url"], "AGENT_AUTH_JSON": json.dumps(env.get("auth", {})),
        "AGENT_VARIABLES_JSON": json.dumps(env.get("variables", {})),
        "AGENT_SECRET_VARIABLES_JSON": json.dumps(env.get("secret_variables", [])),
        "AGENT_RECOVERY_POLICY": env.get("recovery_policy", ""),
        "AGENT_TIMEOUT": str(env.get("timeout", 10)),
    })
    with rt.db() as connection:
        run_row = connection.execute("SELECT name, environment_name FROM runs WHERE id=?", (run_id,)).fetchone()
        connection.execute("UPDATE runs SET status='running',allure_status='running',allure_error=NULL WHERE id=?", (run_id,))
    write_allure_metadata(run_id, str(run_row["name"] if run_row else ""),
                          str(run_row["environment_name"] if run_row else ""), allure_dir)
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--tb=no", "--disable-warnings", "-p", "no:cacheprovider",
             "--alluredir", str(allure_dir), str(HARNESS_DIR / "test_generated.py")],
            cwd=ROOT, env=process_env, text=True, capture_output=True, timeout=120,
        )
        results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else []
        passed = sum(1 for item in results if item.get("outcome") == "passed")
        failed = max(0, len(cases) - passed)
        status = "passed" if completed.returncode == 0 and failed == 0 else "failed"
        if not results and env.get('recovery_policy'):
            results = tasks.checkpoint_results(rt.LOCAL_DIR, run_id, cases)
            passed = sum(item['outcome'] == 'passed' for item in results)
            failed = len(cases) - passed
            status = 'error'
        if not results and cases:
            results = [{"id": item.get("id"), "name": item["name"], "outcome": "error", "method": item["method"], "path": item["path"],
                        "expectedStatus": item["expectedStatus"], "message": "pytest 未返回结果"}
                       for item in cases]
            failed = len(cases)
            status = "error"
        allure_status, allure_error = generate_allure_report(run_id)
        with rt.db() as connection:
            connection.execute(
                "UPDATE runs SET status=?, pass_count=?, fail_count=?, finished_at=?, results_json=?, allure_status=?, allure_error=? WHERE id=?",
                (status, passed, failed, rt.now(), json.dumps(results, ensure_ascii=False), allure_status, allure_error, run_id),
            )
    except Exception as error:
        timeout = isinstance(error, subprocess.TimeoutExpired)
        reason = '执行超过 120 秒限制' if timeout else '执行异常，结果待核对'
        results = tasks.checkpoint_results(rt.LOCAL_DIR, run_id, cases) if env.get('recovery_policy') else []
        passed = sum(item['outcome'] == 'passed' for item in results)
        results.extend({"id": item.get("id"), "name": item["name"], "outcome": "error", "method": item["method"],
                        "path": item["path"], "expectedStatus": item["expectedStatus"], "message": reason}
                       for item in cases[len(results):])
        allure_status, allure_error = generate_allure_report(run_id)
        with rt.db() as connection:
            connection.execute("UPDATE runs SET status='error', pass_count=?, fail_count=?, finished_at=?, results_json=?, error=?, allure_status=?, allure_error=? WHERE id=?",
                               (passed, len(cases) - passed, rt.now(), json.dumps(results, ensure_ascii=False),
                                "pytest timeout" if timeout else reason, allure_status, allure_error, run_id))
    finally:
        try:
            cases_path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            from .notifier import notify_for_completed_run
            notify_for_completed_run(run_id)
        except Exception:
            pass

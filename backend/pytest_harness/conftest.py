import json
import os
from pathlib import Path

import pytest

try:
    import allure
except ImportError:  # Allure is optional for direct harness use.
    allure = None


RESULTS = []


def pytest_collection_modifyitems(session, config, items):
    """Keep request data available to the harness, but never expose it as an Allure parameter."""
    for item in items:
        callspec = getattr(item, "callspec", None)
        if callspec is None or "case" not in callspec.params:
            continue
        original = callspec.params["case"]
        item._agent_original_case = original
        callspec.params["case"] = {
            "id": original.get("id"), "name": original.get("name"), "method": original.get("method"),
            "expectedStatus": original.get("expectedStatus"),
        }


def attach_allure_details(details):
    if allure is None:
        return
    try:
        name = str(details.get("name") or details.get("id") or "接口用例")
        allure.dynamic.title(name)
        allure.dynamic.label("feature", "接口自动化")
        if details.get("id"):
            allure.dynamic.parameter("caseId", str(details["id"]))
        payload = json.dumps(details, ensure_ascii=False, indent=2)
        allure.attach(payload, name="执行详情（已脱敏）", attachment_type=allure.attachment_type.JSON)
        if recovery := details.get('recovery'):
            attach_recovery(recovery)
        for index, step in enumerate(details.get("steps") or [], 1):
            outcome = step.get("outcome", "unknown")
            step_name = step.get("name") or f"步骤 {index}"
            with allure.step(f"{outcome} · {step_name}"):
                if recovery := step.get('recovery'):
                    attach_recovery(recovery)
                allure.attach(json.dumps(step, ensure_ascii=False, indent=2), name="步骤详情（已脱敏）",
                              attachment_type=allure.attachment_type.JSON)
    except Exception:
        # Reporting must never change the test result or expose a credential.
        return


def attach_recovery(recovery):
    outcome = '恢复后通过' if recovery['outcome'] == 'passed' else '自动恢复未成功'
    allure.attach(json.dumps(recovery, ensure_ascii=False, indent=2),
                  name=f"{outcome} · {recovery.get('strategy', '安全复测')}", attachment_type=allure.attachment_type.JSON)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when != "call":
        return
    case = getattr(item, "_agent_original_case", item.funcargs.get("case") or {})
    details = getattr(item, "_api_result", {
        "id": case.get("id"), "name": case.get("name"), "path": case.get("path"), "method": case.get("method"),
        "expectedStatus": case.get("expectedStatus"),
    })
    details["outcome"] = "passed" if report.passed else "failed"
    if report.failed and not details.get("message"):
        details["message"] = "执行请求失败，请检查用例配置"
    attach_allure_details(details)
    RESULTS.append(details)
    if checkpoint := os.environ.get('AGENT_CHECKPOINT_PATH'):
        # One complete line per finished case. A torn last line is ignored on recovery.
        try:
            with Path(checkpoint).open('a', encoding='utf-8') as output:
                output.write(json.dumps(details, ensure_ascii=False) + '\n')
        except OSError:
            pass  # Reporting failure must never trigger another business request.


def pytest_sessionfinish(session, exitstatus):
    target = os.environ.get("AGENT_RESULTS_PATH")
    if target:
        Path(target).write_text(json.dumps(RESULTS, ensure_ascii=False), encoding="utf-8")

import json
import os
import time
from pathlib import Path
from urllib.parse import quote

import pytest
import requests

from backend.environment_login import TOKEN_VARIABLE, bearer_token, direct_test_session, needs_environment_token, response_access_token
from backend.pytest_harness.assertions import evaluate_assertions
from backend.pytest_harness.diagnostics import (
    MissingFieldsError, deferred_auth_fields, is_empty, missing_request_fields, needs_required_check,
    redact_text, response_business_code, response_diagnostics,
)
from backend.pytest_harness.variables import VariableError, resolve_auth, resolve_case, response_value
from backend.pytest_harness.shop_order import OrderRun
from backend.pytest_harness.recovery import record_recovery, send_with_recovery


def load_cases():
    path = os.environ.get("AGENT_CASES_PATH")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else []


def make_auth(auth, session):
    mode = auth.get("mode", "none")
    headers = {}
    query = {}
    basic = None
    if mode == "bearer" and auth.get("token"):
        headers["Authorization"] = "Bearer " + auth["token"]
    elif mode == "basic":
        basic = (auth.get("username", ""), auth.get("password", ""))
    elif mode == "api_key_header" and auth.get("apiKey"):
        headers[auth.get("apiKeyName") or "X-API-Key"] = auth["apiKey"]
    elif mode == "api_key_query" and auth.get("apiKey"):
        query[auth.get("apiKeyName") or "api_key"] = auth["apiKey"]
    elif mode == "oauth2":
        token_url = auth.get("tokenUrl")
        if token_url and auth.get("clientId"):
            response = session.post(token_url, data={"grant_type": "client_credentials", "client_id": auth["clientId"],
                                                     "client_secret": auth.get("clientSecret", ""), "scope": auth.get("scope", "")}, timeout=10)
            response.raise_for_status()
            token = response.json().get("access_token")
            if token:
                headers["Authorization"] = "Bearer " + token
    return headers, query, basic


def safe_preview(payload, secrets=(), *, truncate=True):
    sensitive = ("password", "token", "secret", "authorization", "api_key", "apikey", "cookie", "credential")
    if any(type(payload) is type(secret) and payload == secret for secret in secrets):
        return "[已脱敏]"
    if isinstance(payload, dict):
        items = list(payload.items())[:60] if truncate else payload.items()
        return {
            redact_text(key, secrets): "[已脱敏]" if any(marker in key.lower() for marker in sensitive)
            else safe_preview(value, secrets, truncate=truncate) for key, value in items
        }
    if isinstance(payload, list):
        return [safe_preview(value, secrets, truncate=truncate) for value in (payload[:20] if truncate else payload)]
    if isinstance(payload, str):
        text = redact_text(payload, secrets)
        return text[:800] if truncate else text
    return payload


def request_body_secrets(body):
    if isinstance(body, list):
        for item in body:
            yield from request_body_secrets(item)
    elif isinstance(body, dict):
        for key, value in body.items():
            if isinstance(value, str) and any(marker in key.lower() for marker in ("password", "token", "secret", "signature", "credential", "apikey", "api_key")):
                yield value
            else:
                yield from request_body_secrets(value)


def flow_step_auth(step, environment_auth, variables, flow_token):
    if step.get("authOverride") == "none":
        return {}, None
    mode = environment_auth.get("mode")
    if step.get("loginEndpoint") and mode == "bearer":
        return {}, None
    explicit = any(key.lower() == "authorization" and not is_empty(value) for key, value in (step.get("headers") or {}).items())
    bearer = None if explicit else flow_token
    if (explicit or bearer) and mode in ("bearer", "basic", "oauth2"):
        return {}, bearer
    auth = resolve_auth(environment_auth, variables)
    if (explicit or bearer) and mode == "api_key_header" and (auth.get("apiKeyName") or "").lower() == "authorization":
        return {}, bearer
    return auth, bearer


def safe_headers(headers, secrets=()):
    sensitive = ("password", "token", "secret", "api-key", "api_key", "apikey", "cookie", "credential", "x-auth")
    sanitized = {}
    for key, value in list((headers or {}).items())[:30]:
        redacted_key = redact_text(str(key), secrets)
        lowered = str(key).lower()
        raw_val = "" if value is None else str(value)
        if lowered == "authorization":
            lower_val = raw_val.lower()
            if lower_val.startswith("bearer "):
                sanitized[redacted_key] = "Bearer [已脱敏]"
            elif lower_val.startswith("basic "):
                sanitized[redacted_key] = "Basic [已脱敏]"
            else:
                sanitized[redacted_key] = "[已脱敏]"
        elif any(marker in lowered for marker in sensitive):
            sanitized[redacted_key] = "[已脱敏]"
        else:
            sanitized[redacted_key] = redact_text(raw_val, secrets)[:400]
    return sanitized


def selected_response_headers(response, secrets=()):
    if response is None:
        return {}
    raw = dict(getattr(response, "headers", None) or {})
    if not raw:
        return {}
    return safe_headers(raw, secrets)


def describe_request_auth(step, auth, flow_token, explicit_headers, safe_body, secret_values):
    if step.get("authOverride") == "none":
        return "无认证（用例覆盖）", None
    auth_account = None
    if isinstance(safe_body, dict):
        for field in ("account", "username", "email", "phone", "mobile"):
            candidate = safe_body.get(field)
            if isinstance(candidate, str) and candidate.strip() and "[已脱敏]" not in candidate:
                auth_account = candidate.strip()
                break
    if flow_token:
        return "Bearer Token（环境/链路自动鉴权）", auth_account
    explicit = any(str(k).lower() == "authorization" and not is_empty(v) for k, v in (explicit_headers or {}).items())
    if explicit:
        return "自定义 Authorization 头", auth_account
    mode = (auth or {}).get("mode", "none")
    if mode == "bearer" and auth.get("token"):
        return "Bearer Token（环境认证）", auth_account
    if mode == "basic":
        raw_user = str(auth.get("username") or "").strip()
        if raw_user and redact_text(raw_user, secret_values) == raw_user:
            auth_account = raw_user
        return "Basic Auth", auth_account
    if mode == "api_key_header" and auth.get("apiKey"):
        return f"API Key (Header: {auth.get('apiKeyName') or 'X-API-Key'})", auth_account
    if mode == "api_key_query" and auth.get("apiKey"):
        return f"API Key (Query: {auth.get('apiKeyName') or 'api_key'})", auth_account
    if mode == "oauth2" and auth.get("tokenUrl") and auth.get("clientId"):
        raw_client = str(auth.get("clientId") or "").strip()
        if raw_client and redact_text(raw_client, secret_values) == raw_client:
            auth_account = raw_client
        return "OAuth2 Client Credentials", auth_account
    return "无认证", auth_account


def request_step(step, session, base_url, auth, variable_secrets, *, flow_token=None, capture_request=None):
    path = step.get("path", "")
    for key, value in (step.get("pathValues") or {}).items():
        if not is_empty(value) or not needs_required_check(step):
            path = path.replace("{" + key + "}", quote("" if value is None else str(value), safe=""))
    explicit_headers = dict(step.get("headers") or {})
    headers = dict(explicit_headers)
    query = dict(step.get("query") or {})
    if needs_required_check(step):
        missing = missing_request_fields(step, path, query, headers,
                                         deferred=deferred_auth_fields(step, auth, may_have_flow_token=bool(flow_token)),
                                         defer_cookies=True)
        if missing:
            raise MissingFieldsError([redact_text(field, variable_secrets) for field in missing])
    if step.get("authOverride") == "none":
        auth_headers, auth_query, basic = {}, {}, None
    else:
        auth_headers, auth_query, basic = make_auth(auth, session)
        if flow_token:
            auth_headers["Authorization"] = "Bearer " + flow_token
    injected_headers = {key.lower() for key in auth_headers}
    headers = {key: value for key, value in headers.items() if key.lower() not in injected_headers}
    headers.update(auth_headers)
    query.update(auth_query)
    body = step.get("body")
    secret_values = [*variable_secrets, *auth_query.values(), *auth_headers.values(), *request_body_secrets(body)]
    secret_values.extend(value for key, value in headers.items() if any(marker in key.lower() for marker in ("authorization", "token", "secret", "api-key", "apikey", "cookie")))
    secret_values.extend(str(auth.get(key)) for key in ("token", "password", "clientSecret", "apiKey") if auth.get(key))
    if basic:
        secret_values.append(basic[1])
    final_url = base_url.rstrip("/") + "/" + path.lstrip("/")
    if needs_required_check(step):
        headers = {key: value for key, value in headers.items() if not is_empty(value)}
        query = {key: value for key, value in query.items() if not is_empty(value)}
    diagnostic_headers = headers.copy()
    if basic:
        diagnostic_headers["Authorization"] = "Basic [已脱敏]"
    if any(param["in"] == "cookie" for param in (step.get("requestContract") or {}).get("params", [])):
        prepared = session.prepare_request(requests.Request(step["method"], final_url, headers=headers))
        diagnostic_headers["Cookie"] = prepared.headers.get("Cookie", "")
    if capture_request is not None:
        safe_body = safe_preview(body, secret_values) if body is not None else None
        auth_mode_label, auth_account = describe_request_auth(
            step, auth, flow_token, explicit_headers, safe_body, secret_values
        )
        capture_request.clear()
        capture_request.update({
            "method": step["method"].upper(),
            "url": redact_text(final_url, secret_values),
            "headers": safe_headers(diagnostic_headers, secret_values),
            "query": safe_preview(query, secret_values) if query else {},
            "body": safe_body,
            "authMode": auth_mode_label,
            **({"authAccount": auth_account} if auth_account else {}),
        })
    missing = missing_request_fields(step, path, query, diagnostic_headers)
    if missing and needs_required_check(step):
        raise MissingFieldsError([redact_text(field, secret_values) for field in missing])

    def _should_send_raw_body() -> bool:
        if not isinstance(body, str):
            return False
        content_type = next((str(v).lower() for k, v in headers.items() if str(k).lower() == "content-type"), "")
        if content_type and "json" not in content_type:
            return True
        try:
            json.loads(body)
            return False
        except ValueError:
            return True

    def send():
        if _should_send_raw_body():
            send_headers = dict(headers)
            if not any(str(k).lower() == "content-type" for k in send_headers):
                send_headers["Content-Type"] = "application/json"
            return session.request(step["method"].upper(), final_url, params=query, headers=send_headers,
                                   data=body.encode("utf-8"), auth=basic, timeout=int(os.environ.get("AGENT_TIMEOUT", "10")))
        return session.request(step["method"].upper(), final_url, params=query, headers=headers,
                               json=body, auth=basic, timeout=int(os.environ.get("AGENT_TIMEOUT", "10")))

    started = time.perf_counter()
    response = send_with_recovery(step, send, secret_values)
    duration = round((time.perf_counter() - started) * 1000, 1)
    return response, duration, path, secret_values, missing if response.status_code != int(step["expectedStatus"]) else []


def response_preview(response, secrets):
    try:
        return safe_preview(response.json(), secrets)
    except ValueError:
        return "非 JSON 响应正文已省略"


def normalized_business_codes(values):
    return [str(value).strip() for value in values or []
            if isinstance(value, (int, str)) and not isinstance(value, bool) and str(value).strip()]


def business_code_matches(actual, expected):
    expected_values = normalized_business_codes(expected)
    if not expected_values:
        return True
    return actual is not None and str(actual).strip() in expected_values


def business_code_message(actual, expected):
    expected_values = normalized_business_codes(expected)
    if not expected_values:
        return ""
    actual_label = "未返回" if actual is None else str(actual)
    return f"业务码 {actual_label}，预期业务码 {' / '.join(expected_values)}"


def response_assertions(response, expected_status, expected_codes):
    actual_code = response_business_code(response)
    status_matched = response.status_code == int(expected_status)
    code_matched = business_code_matches(actual_code, expected_codes)
    messages = []
    if not status_matched:
        messages.append(f"HTTP {response.status_code}，预期 HTTP {expected_status}")
    if not code_matched:
        messages.append(business_code_message(actual_code, expected_codes))
    return status_matched and code_matched, actual_code, messages


def capture_response(step, response, variables, secrets, successful, *, prefix="flow"):
    for capture in step.get("captures") or []:
        name, pointer = capture["name"], capture["pointer"]
        try:
            value = response_value(response.json(), pointer)
        except (KeyError, IndexError, ValueError):
            if successful:
                raise VariableError(f"无法从响应 {pointer} 提取变量 {prefix}.{name}") from None
            continue
        if capture.get("secret", True):
            secrets.append(value)
        if successful:
            variables[f"{prefix}.{name}"] = value
            if prefix != "flow":
                variables[f"flow.{name}"] = value


def execute_recipe_steps(steps, session, base_url, auth, variables, secrets, *, phase="setup"):
    """Execute generic setup or teardown HTTP steps, exporting captured variables."""
    results = []
    recipe_token = None
    for step in steps or []:
        expected = int(step.get("expectedStatus", 200))
        detail = {
            "phase": phase,
            "name": step.get("name") or step.get("path", phase),
            "method": step["method"],
            "path": step["path"],
            "expectedStatus": expected,
        }
        try:
            resolved = resolve_case(step, variables)
            env_token = bearer_token(variables.get(TOKEN_VARIABLE)) if auth.get("mode") == "bearer" and needs_environment_token(step) else None
            request_auth, bearer = flow_step_auth(resolved, auth, variables, recipe_token or env_token)
            response, duration, path, req_secrets, _ = request_step(resolved, session, base_url, request_auth, secrets, flow_token=bearer)
            matched, _, messages = response_assertions(response, expected, step.get("expectedBusinessCodes") or [])
            access_token = response_access_token(response)
            if access_token:
                secrets.append(access_token)
                if matched and 200 <= response.status_code < 300:
                    recipe_token = access_token
                    variables[TOKEN_VARIABLE] = access_token
            capture_response(step, response, variables, secrets, matched, prefix="setup" if phase == "setup" else "teardown")
            detail.update(
                actualStatus=response.status_code,
                durationMs=duration,
                path=redact_text(path, req_secrets),
                outcome="passed" if matched else "failed",
            )
            if not matched:
                detail["message"] = "；".join(messages)
        except Exception as error:
            detail.update(outcome="failed", message=str(error))
        results.append(detail)
        if phase == "setup" and detail["outcome"] != "passed":
            break
    return results


@pytest.fixture(scope="session", autouse=True)
def _session_recipes():
    setup_raw = os.environ.get("AGENT_SETUP_STEPS_JSON")
    teardown_raw = os.environ.get("AGENT_TEARDOWN_STEPS_JSON")
    setup_steps = json.loads(setup_raw) if setup_raw else []
    teardown_steps = json.loads(teardown_raw) if teardown_raw else []
    shared_vars: dict = {}
    shared_secrets: list = []
    if setup_steps or teardown_steps:
        base_url = os.environ.get("AGENT_BASE_URL", "")
        auth = json.loads(os.environ.get("AGENT_AUTH_JSON", "{}"))
        variables = json.loads(os.environ.get("AGENT_VARIABLES_JSON", "{}"))
        secrets = [variables[name] for name in json.loads(os.environ.get("AGENT_SECRET_VARIABLES_JSON", "[]")) if name in variables]
        if setup_steps and base_url:
            with direct_test_session() as session:
                execute_recipe_steps(setup_steps, session, base_url, auth, variables, secrets, phase="setup")
            shared_vars = variables
            shared_secrets = secrets
        yield shared_vars, shared_secrets
        if teardown_steps and base_url:
            try:
                with direct_test_session() as session:
                    execute_recipe_steps(teardown_steps, session, base_url, auth, variables, secrets, phase="teardown")
            except Exception:
                pass
    else:
        yield shared_vars, shared_secrets


def run_flow(case, session, base_url, auth, variables, secrets):
    variables = dict(variables)
    results = []
    started = time.perf_counter()
    failed = None
    flow_token = None
    shop = OrderRun(variables, lambda step: _request_flow_step(
        step, session, base_url, auth, variables, secrets, flow_token
    )) if any(step.get('shopAction') for step in case['steps']) else None
    for index, step in enumerate(case["steps"]):
        expected = int(step.get("expectedStatus", 200))
        expected_codes = step.get("expectedBusinessCodes") or []
        detail = {"name": step.get("name") or step["path"], "method": step["method"],
                  "path": step["path"], "expectedStatus": expected}
        if expected_codes:
            detail["expectedBusinessCodes"] = expected_codes
        results.append(detail)
        if failed:
            detail.update(outcome="skipped", message="前置步骤失败")
            continue
        response = None
        recovery_error = None
        request_secrets = []
        captured_request = {}
        detail['evidence'] = []
        try:
            if shop and step.get('shopAction'):
                shop.execute(step, detail)
                detail['outcome'] = 'passed'
            else:
                resolved = resolve_case(step, variables)
                environment_token = bearer_token(variables.get(TOKEN_VARIABLE)) if auth.get("mode") == "bearer" and needs_environment_token(step) else None
                request_auth, bearer = flow_step_auth(resolved, auth, variables, flow_token or environment_token)
                response, duration, path, request_secrets, missing = request_step(
                    resolved, session, base_url, request_auth, secrets, flow_token=bearer, capture_request=captured_request
                )
                detail.update(actualStatus=response.status_code, durationMs=duration, path=redact_text(path, request_secrets))
                if captured_request:
                    detail["requestDetails"] = captured_request
                actual_code = response_business_code(response)
                if actual_code is not None:
                    detail["actualBusinessCode"] = actual_code
                if missing:
                    detail["missingFields"] = [redact_text(field, request_secrets) for field in missing]
                matched, actual_code, messages = response_assertions(response, expected, expected_codes)
                step_assertions = step.get("assertions") or []
                if step_assertions:
                    a_ok, a_results, a_messages = evaluate_assertions(response, duration, step_assertions)
                    detail["assertionResults"] = safe_preview(a_results, [*request_secrets, *secrets])
                    if not a_ok:
                        matched = False
                        messages.extend(a_messages)
                access_token = response_access_token(response)
                if access_token:
                    secrets.append(access_token)
                    if matched and 200 <= response.status_code < 300:
                        flow_token = access_token
                        variables[TOKEN_VARIABLE] = access_token
                login_needs_token = step.get('loginEndpoint') and 200 <= expected < 300 and any(
                    needs_environment_token(later)
                    for later in case['steps'][index + 1:]
                )
                if matched and login_needs_token and not access_token:
                    raise VariableError('登录响应缺少 Bearer access_token，后续依赖步骤已阻止')
                capture_response(step, response, variables, secrets, matched)
                if not matched:
                    detail.update(outcome="failed", message="；".join(messages))
                else:
                    detail["outcome"] = "passed"
        except MissingFieldsError as error:
            detail.update(outcome="failed", message=str(error), missingFields=error.fields, preflightBlocked=True)
            if captured_request:
                detail["requestDetails"] = captured_request
        except VariableError as error:
            detail.update(outcome="failed", message=str(error))
        except requests.RequestException as error:
            recovery_error = error
            detail.update(outcome="error", message=f"{type(error).__name__}: 请求未能完成，请检查目标服务状态与网络连接")
            if captured_request:
                detail["requestDetails"] = captured_request
        if response is not None:
            record_recovery(detail, response, passed=detail.get("outcome") == "passed")
            all_secrets = [*request_secrets, *secrets]
            detail["responsePreview"] = response_preview(response, all_secrets)
            resp_headers = selected_response_headers(response, all_secrets)
            if resp_headers:
                detail["responseHeaders"] = resp_headers
            detail["responseSize"] = len(response.content or b"")
            if detail["outcome"] != "passed":
                detail.update(response_diagnostics(detail["responsePreview"]))
        elif recovery_error is not None:
            record_recovery(detail, recovery_error, passed=False)
        if detail.get('recovery'):
            detail['recovery']['outcome'] = 'passed' if detail['outcome'] == 'passed' else 'failed'
        if detail["outcome"] != "passed":
            failed = detail
    result = {"id": case.get("id"), "name": case["name"], "method": "FLOW", "path": f"{len(case['steps'])} 个步骤", "expectedStatus": 200,
              "durationMs": round((time.perf_counter() - started) * 1000, 1), "steps": results}
    if failed:
        cause = failed.get('message') or failed.get('responseMessage')
        result["message"] = f"流程步骤失败：{failed['name']}" + (f"；{cause}" if cause else "")
    return result, failed is None


def _request_flow_step(step, session, base_url, auth, variables, secrets, flow_token):
    resolved = resolve_case(step, variables)
    environment_token = bearer_token(variables.get(TOKEN_VARIABLE)) if auth.get('mode') == 'bearer' and needs_environment_token(step) else None
    request_auth, bearer = flow_step_auth(resolved, auth, variables, flow_token or environment_token)
    return request_step(resolved, session, base_url, request_auth, secrets, flow_token=bearer)


@pytest.mark.parametrize("case", load_cases(), ids=lambda item: item.get("name", item.get("id", "case")))
def test_generated_case(case, request, _session_recipes):
    # conftest replaces the parametrized value with a safe summary for Allure.
    # Restore the original request only inside the harness execution path.
    case = getattr(request.node, "_agent_original_case", case)
    base_url = os.environ["AGENT_BASE_URL"]
    auth = json.loads(os.environ.get("AGENT_AUTH_JSON", "{}"))
    recipe_vars, recipe_secrets = _session_recipes
    variables = {**json.loads(os.environ.get("AGENT_VARIABLES_JSON", "{}")), **recipe_vars}
    variable_secrets = [variables[name] for name in json.loads(os.environ.get("AGENT_SECRET_VARIABLES_JSON", "[]")) if name in variables]
    variable_secrets.extend(recipe_secrets)
    if case.get("authOverride") == "none":
        auth = {"mode": "none"}
    if case.get("steps"):
        with direct_test_session() as session:
            result, passed = run_flow(case, session, base_url, auth, variables, variable_secrets)
        request.node._api_result = result
        assert passed
        return
    try:
        environment_token = bearer_token(variables.get(TOKEN_VARIABLE)) if auth.get("mode") == "bearer" and needs_environment_token(case) else None
        case = resolve_case(case, variables)
        auth, bearer = flow_step_auth(case, auth, variables, environment_token)
    except VariableError as error:
        request.node._api_result = {"id": case.get("id"), "name": case["name"], "method": case["method"], "path": case["path"],
                                    "expectedStatus": case["expectedStatus"], "message": str(error)}
        pytest.fail(str(error), pytrace=False)
    started = time.perf_counter()
    response = None
    captured_request = {}
    try:
        with direct_test_session() as session:
            response, duration, path, secrets, missing = request_step(
                case, session, base_url, auth, variable_secrets, flow_token=bearer, capture_request=captured_request
            )
        preview = response_preview(response, secrets)
        expected_codes = case.get("expectedBusinessCodes") or []
        matched, actual_code, messages = response_assertions(response, case["expectedStatus"], expected_codes)
        case_assertions = case.get("assertions") or []
        assertion_results = None
        if case_assertions:
            a_ok, a_results, a_messages = evaluate_assertions(response, duration, case_assertions)
            assertion_results = safe_preview(a_results, secrets)
            if not a_ok:
                matched = False
                messages.extend(a_messages)
        request.node._api_result = {"id": case.get("id"), "name": case["name"], "method": case["method"], "path": redact_text(path, secrets),
                                    "expectedStatus": int(case["expectedStatus"]), "actualStatus": response.status_code,
                                    "durationMs": duration, "responsePreview": preview}
        if captured_request:
            request.node._api_result["requestDetails"] = captured_request
        resp_headers = selected_response_headers(response, secrets)
        if resp_headers:
            request.node._api_result["responseHeaders"] = resp_headers
        request.node._api_result["responseSize"] = len(response.content or b"")
        if assertion_results is not None:
            request.node._api_result["assertionResults"] = assertion_results
        if expected_codes:
            request.node._api_result["expectedBusinessCodes"] = expected_codes
        if actual_code is not None:
            request.node._api_result["actualBusinessCode"] = actual_code
        if messages:
            request.node._api_result.update(message="；".join(messages), **response_diagnostics(preview))
            if missing and response.status_code != int(case["expectedStatus"]):
                request.node._api_result["missingFields"] = [redact_text(field, secrets) for field in missing]
        record_recovery(request.node._api_result, response, passed=matched)
        assert matched, "；".join(messages)
    except MissingFieldsError as error:
        request.node._api_result = {"id": case.get("id"), "name": case["name"], "method": case["method"], "path": redact_text(case["path"], variable_secrets),
                                    "expectedStatus": int(case["expectedStatus"]), "message": str(error),
                                    "missingFields": error.fields, "preflightBlocked": True}
        if captured_request:
            request.node._api_result["requestDetails"] = captured_request
        pytest.fail(str(error), pytrace=False)
    except requests.RequestException as error:
        request.node._api_result = {"id": case.get("id"), "name": case["name"], "method": case["method"], "path": redact_text(case["path"], variable_secrets),
                                    "expectedStatus": int(case["expectedStatus"]), "message": f"{type(error).__name__}: 请求未能完成，请检查目标服务状态与网络连接",
                                    "durationMs": round((time.perf_counter() - started) * 1000, 1)}
        if captured_request:
            request.node._api_result["requestDetails"] = captured_request
        record_recovery(request.node._api_result, error, passed=False)
        pytest.fail(request.node._api_result["message"], pytrace=False)

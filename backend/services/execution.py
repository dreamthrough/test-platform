"""Run serialization, contract attachment, and login endpoint resolution helpers."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from ..runtime import rt
from ..environment_login import (
    ACCOUNT_VARIABLE,
    PASSWORD_VARIABLE,
    TOKEN_VARIABLE,
    LoginError,
    bearer_prerequisites,
    bearer_token,
    is_login_route,
    login_variables,
)
from ..pytest_harness.diagnostics import preflight_issues
from ..pytest_harness.variables import VariableError, resolve_auth
from .allure import allure_report_info
from .openapi import response_business_codes, security_schemes_from_document
from .secrets import resolve_runtime_secrets


LEGACY_CASE_RUN_NAME = "接口回归计划"


def case_run_name(first_case_name: str, case_total: int) -> str:
    return first_case_name if case_total == 1 else f"{first_case_name} 等 {case_total} 条用例"


def add_report_diagnostics(result):
    if result.get("outcome") in ("failed", "error"):
        for key, value in rt.response_diagnostics(result.get("responsePreview")).items():
            result.setdefault(key, value)
    for step in result.get("steps") or []:
        add_report_diagnostics(step)


def run_summary_wire(row, first_result_name=None, first_result_method=None) -> dict[str, Any]:
    name, kind = row["name"], row["kind"]
    if kind in ("cases", "flow") and row["case_total"] == 1 and first_result_method == "FLOW":
        name, kind = first_result_name or name, "flow"
    elif kind == "cases" and name == LEGACY_CASE_RUN_NAME and first_result_name:
        name = case_run_name(first_result_name, row["case_total"])
    return {"id": row["id"], "status": row["status"], "caseTotal": row["case_total"], "passCount": row["pass_count"],
            "failCount": row["fail_count"], "environmentName": row["environment_name"], "startedAt": row["started_at"],
            "finishedAt": row["finished_at"], "name": name, "kind": kind, "skippedCount": row["skipped_count"],
            **allure_report_info(row["id"], row)}


def run_wire(row) -> dict[str, Any]:
    results = json.loads(row["results_json"])
    first_result = results[0] if results else {}
    for result in results:
        add_report_diagnostics(result)
    return {**run_summary_wire(row, first_result.get("name"), first_result.get("method")), "results": results}


def request_contract(endpoint_params, body):
    params = [{"name": param["name"], "in": param["in"]} for param in endpoint_params
              if (param.get("required") or param.get("in") == "path") and param.get("name")
              and param.get("in") in {"path", "query", "header", "cookie"}]
    body = body or {}
    return {"params": params, "body": {"required": body.get("required"), "schema": body.get("schema")}}


def matches_request(definition, request):
    route = "[^/]+".join(re.escape(part) for part in re.split(r"\{[^{}]+\}", definition["path"].partition("?")[0]))
    return definition["method"] == request["method"] and bool(re.fullmatch(route, request["path"].partition("?")[0]))


def attach_run_definitions(connection, cases, rows):
    case_ids = [case["id"] for case in cases if case.get("steps")]
    flows = {}
    if case_ids:
        flows = {row["case_id"]: row for row in connection.execute(
            f"SELECT case_id,name,endpoint_ids_json FROM flows WHERE case_id IN ({','.join('?' for _ in case_ids)})", case_ids
        )}
    requests = []
    for case in cases:
        if flow := flows.get(case["id"]):
            case["name"] = flow["name"]
            if all(step.get('endpointId') for step in case['steps']):
                requests.extend((step['endpointId'], step) for step in case['steps'])
            else:
                requests.extend(zip(json.loads(flow["endpoint_ids_json"]), case["steps"]))
        elif case.get('steps'):
            requests.extend((step.get('endpointId'), step) for step in case['steps'] if step.get('endpointId'))
        else:
            stored = rows[case["id"]]["request_definition_json"]
            definition = json.loads(stored) if stored else None
            if definition and matches_request(definition, case):
                case["requestContract"] = definition["contract"]
            if case["endpointId"]:
                requests.append((case["endpointId"], case))
    endpoint_ids = list(dict.fromkeys(endpoint_id for endpoint_id, _ in requests))
    if not endpoint_ids:
        return
    definitions = {row["id"]: row for row in connection.execute(f"""SELECT e.id,e.method,e.path,e.params_json,e.body_json,
        e.responses_json,
        e.security_json,e.spec_id,s.raw_json AS spec_raw_json
        FROM endpoints e LEFT JOIN specs s ON s.id=e.spec_id WHERE e.id IN ({','.join('?' for _ in endpoint_ids)})""", endpoint_ids)}
    for endpoint_id, request in requests:
        endpoint = definitions.get(endpoint_id)
        if not endpoint or not matches_request(endpoint, request):
            continue
        params = json.loads(endpoint["params_json"])
        if "requestContract" not in request:
            request["requestContract"] = request_contract(params, json.loads(endpoint["body_json"] or "{}"))
        if codes := response_business_codes(
                json.loads(endpoint["responses_json"] or "{}"), int(request.get("expectedStatus", 200))):
            request["expectedBusinessCodes"] = codes
        spec_doc = json.loads(endpoint["spec_raw_json"]) if endpoint["spec_raw_json"] else {}
        schemes = security_schemes_from_document(spec_doc)
        security = json.loads(endpoint["security_json"])
        if any(str((schemes.get(name) or {}).get("scheme", "")).lower() == "bearer"
               or (name not in schemes and "bearer" in name.lower()) for name in security):
            request["requiresBearer"] = True
            request["authSpecId"] = endpoint["spec_id"]
        if not security and is_login_route(endpoint["method"], endpoint["path"]):
            request["loginEndpoint"] = True


def login_endpoint_for_run(connection, requests):
    candidates = []
    for spec_id in sorted({step["authSpecId"] for step in requests}):
        definitions = []
        for row in connection.execute("""SELECT DISTINCT e.id,e.path,e.body_json,e.params_json FROM endpoints e
            LEFT JOIN spec_endpoints se ON se.endpoint_id=e.id
            WHERE (e.spec_id=? OR se.spec_id=?) AND e.method='POST' AND e.security_json='[]'""", (spec_id, spec_id)):
            if not is_login_route("POST", row["path"]):
                continue
            body = json.loads(row["body_json"] or "{}")
            if "application/json" not in (body.get("content") or {}) or any(
                    param.get("required") for param in json.loads(row["params_json"])):
                continue
            definitions.append((row["path"], body.get("schema") or {}))
        if len(definitions) != 1:
            raise HTTPException(422, f"自动登录未执行：接口文档未找到唯一的 JSON 登录接口，请在环境中填写 {TOKEN_VARIABLE}")
        candidates.extend(definitions)
    path, schema = candidates[0]
    if any(candidate != (path, schema) for candidate in candidates[1:]):
        raise HTTPException(422, f"所选用例需要不同的登录接口，请分开运行或为当前环境填写 {TOKEN_VARIABLE}")
    return path, schema


class RunPreparationError(Exception):
    def __init__(self, status_code: int, detail: Any, summary: str | None = None):
        super().__init__(summary or str(detail))
        self.status_code = status_code
        self.detail = detail
        self.summary = summary or (detail if isinstance(detail, str) else str(detail))


@dataclass
class PreparedRunEnvironment:
    base_url: str
    auth: dict[str, Any]
    variables: dict[str, str]
    secret_names: list[str]
    timeout_seconds: int
    has_stored_secrets: bool
    protected: bool
    needs_login: bool
    token: str | None
    credentials: tuple[str, str] | None = None
    login_path: str | None = None
    login_schema: dict[str, Any] | None = None


def prepare_run_environment(
    connection,
    env,
    cases: list[dict[str, Any]],
    *,
    request_auth: dict[str, Any] | None = None,
    request_secret_variables: dict[str, str] | None = None,
    request_settings: dict[str, Any] | None = None,
    variable_overrides: dict[str, str] | None = None,
) -> PreparedRunEnvironment:
    """Resolve encrypted env secrets, merge overrides, run preflight checks, and detect auto-login."""
    merged_auth, merged_secrets, merged_settings = resolve_runtime_secrets(
        connection,
        env["id"],
        request_auth=request_auth,
        request_secret_variables=request_secret_variables,
        request_settings=request_settings,
    )
    try:
        timeout_seconds = min(60, max(1, int(merged_settings.get("timeoutSec", 10))))
    except (TypeError, ValueError):
        timeout_seconds = 10

    variables: dict[str, str] = {}
    secret_names: list[str] = []
    for variable in json.loads(env["variables_json"]):
        key = variable["name"]
        if variable["secret"]:
            value = merged_secrets.get(key, "")
            if value.strip():
                variables[key] = value
                secret_names.append(key)
        else:
            variables[key] = variable["value"]
    for key, value in (variable_overrides or {}).items():
        cleaned_key = str(key).strip()
        if cleaned_key and cleaned_key not in secret_names:
            variables[cleaned_key] = str(value)
    for key in (TOKEN_VARIABLE, PASSWORD_VARIABLE, "password"):
        if key in variables and key not in secret_names:
            secret_names.append(key)

    auth = {**merged_auth, "mode": env["auth_type"]}
    protected = list(bearer_prerequisites(cases)) if env["auth_type"] == "bearer" else []
    token = bearer_token(variables.get(TOKEN_VARIABLE))
    if protected and not token:
        try:
            token = bearer_token(resolve_auth(auth, variables).get("token"))
        except VariableError:
            pass
    needs_login = bool(protected and not token)
    preflight_variables = {**variables, TOKEN_VARIABLE: token or "<待登录>"} if protected else variables
    preflight_auth = {**auth, "token": token or "<待登录>"} if protected else auth
    if issues := preflight_issues(cases, preflight_variables, preflight_auth):
        raise RunPreparationError(
            422,
            {"code": "missing_required_fields", "message": "缺少必填字段", "issues": issues},
            summary="执行前校验失败：缺少必填字段或环境变量",
        )

    credentials = None
    login_path = None
    login_schema = None
    if needs_login:
        credentials = login_variables(variables)
        missing = [key for key, value in zip((ACCOUNT_VARIABLE, PASSWORD_VARIABLE), credentials) if not value]
        if missing:
            raise RunPreparationError(
                422,
                {
                    "code": "missing_required_fields",
                    "message": "缺少自动登录凭据",
                    "issues": [{"caseName": "前置条件：登录当前环境", "fields": [], "missingVariables": missing}],
                },
                summary="缺少自动登录凭据：" + ", ".join(missing),
            )
        try:
            login_path, login_schema = login_endpoint_for_run(connection, protected)
        except HTTPException as exc:
            raise RunPreparationError(exc.status_code, exc.detail) from None

    return PreparedRunEnvironment(
        base_url=env["base_url"],
        auth=auth,
        variables=variables,
        secret_names=secret_names,
        timeout_seconds=timeout_seconds,
        has_stored_secrets=bool(merged_secrets),
        protected=bool(protected),
        needs_login=needs_login,
        token=token,
        credentials=credentials,
        login_path=login_path,
        login_schema=login_schema,
    )


def finalize_run_environment(prepared: PreparedRunEnvironment) -> tuple[dict[str, Any], str | None]:
    """Execute optional bearer auto-login outside DB locks and build the runtime env payload."""
    token = prepared.token
    if prepared.needs_login:
        try:
            token = rt.login_for_token(
                prepared.base_url,
                prepared.login_path,
                prepared.login_schema,
                prepared.credentials,
                prepared.timeout_seconds,
            )
        except LoginError as error:
            raise RunPreparationError(422, str(error)) from None

    variables = dict(prepared.variables)
    secret_names = list(prepared.secret_names)
    if prepared.protected and token:
        variables[TOKEN_VARIABLE] = token
        if TOKEN_VARIABLE not in secret_names:
            secret_names.append(TOKEN_VARIABLE)

    env_payload = {
        "base_url": prepared.base_url,
        "auth": prepared.auth,
        "variables": variables,
        "secret_variables": secret_names,
        "timeout": prepared.timeout_seconds,
    }
    return env_payload, token

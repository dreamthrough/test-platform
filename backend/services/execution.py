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
from ..pytest_harness.diagnostics import preflight_issues, redact_text
from ..pytest_harness.variables import VariableError, resolve_auth
from .allure import allure_report_info
from .openapi import response_business_codes, security_schemes_from_document
from .secrets import resolve_runtime_secrets


LEGACY_CASE_RUN_NAME = "接口回归计划"
ACCOUNT_VAR_CANDIDATES = (ACCOUNT_VARIABLE, "account", "username", "email", "phone", "mobile")
PASSWORD_VAR_CANDIDATES = (PASSWORD_VARIABLE, "password")
SENSITIVE_KEY_MARKERS = ("password", "passwd", "token", "secret", "apikey", "api_key", "cookie", "credential")


def _mask_secret_value(value: str | None) -> str:
    text = str(value or "")
    if not text:
        return "未配置"
    return f"••••••••（已脱敏，共 {len(text)} 位）"


def _is_sensitive_name(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in SENSITIVE_KEY_MARKERS)


def build_run_execution_context(
    env,
    *,
    variables: dict[str, str],
    secret_names: list[str] | set[str],
    auth: dict[str, Any],
    timeout_seconds: int = 10,
    needs_login: bool = False,
    login_path: str | None = None,
    has_token: bool = False,
    is_snapshot: bool = True,
) -> dict[str, Any]:
    """Build a redacted, structured snapshot of the environment, credentials, and variables used in a run."""
    secret_set = set(secret_names)
    secret_values = [str(variables[k]) for k in secret_set if k in variables and str(variables[k])]
    for auth_key in ("token", "password", "clientSecret", "apiKey"):
        raw = auth.get(auth_key)
        if raw:
            secret_values.append(str(raw))

    auth_type = str(env["auth_type"] or "none")
    account_info: dict[str, Any] = {"configured": False, "value": None, "masked": None, "source": None, "secret": False}
    password_info: dict[str, Any] = {"configured": False, "masked": None, "source": None}

    if auth_type == "basic" and str(auth.get("username") or "").strip():
        raw_user = str(auth["username"]).strip()
        redacted_user = redact_text(raw_user, secret_values)
        is_redacted = redacted_user != raw_user
        account_info = {
            "configured": True,
            "value": None if is_redacted else redacted_user,
            "masked": _mask_secret_value(raw_user) if is_redacted else None,
            "source": "basic.username",
            "secret": is_redacted,
        }
    elif auth_type == "oauth2" and str(auth.get("clientId") or "").strip():
        raw_client = str(auth["clientId"]).strip()
        redacted_client = redact_text(raw_client, secret_values)
        is_redacted = redacted_client != raw_client
        account_info = {
            "configured": True,
            "value": None if is_redacted else redacted_client,
            "masked": _mask_secret_value(raw_client) if is_redacted else None,
            "source": "oauth2.clientId",
            "secret": is_redacted,
        }
    else:
        for key in ACCOUNT_VAR_CANDIDATES:
            raw_val = variables.get(key)
            if isinstance(raw_val, str) and raw_val.strip():
                is_sec = key in secret_set or _is_sensitive_name(key)
                redacted_val = redact_text(raw_val, secret_values)
                if is_sec or redacted_val != raw_val:
                    account_info = {
                        "configured": True,
                        "value": None,
                        "masked": _mask_secret_value(raw_val),
                        "source": key,
                        "secret": True,
                    }
                else:
                    account_info = {
                        "configured": True,
                        "value": redacted_val,
                        "masked": None,
                        "source": key,
                        "secret": False,
                    }
                break

    if auth_type == "basic" and str(auth.get("password") or ""):
        password_info = {
            "configured": True,
            "masked": _mask_secret_value(str(auth["password"])),
            "source": "basic.password",
        }
    elif auth_type == "oauth2" and str(auth.get("clientSecret") or ""):
        password_info = {
            "configured": True,
            "masked": _mask_secret_value(str(auth["clientSecret"])),
            "source": "oauth2.clientSecret",
        }
    else:
        for key in PASSWORD_VAR_CANDIDATES:
            raw_val = variables.get(key)
            if isinstance(raw_val, str) and raw_val.strip():
                password_info = {
                    "configured": True,
                    "masked": _mask_secret_value(raw_val),
                    "source": key,
                }
                break

    token_configured = bool(has_token or variables.get(TOKEN_VARIABLE) or auth.get("token"))
    if needs_login:
        token_source = "auto_login"
    elif variables.get(TOKEN_VARIABLE):
        token_source = "env_variable"
    elif auth.get("token"):
        token_source = "auth_config"
    else:
        token_source = "none"

    declared_defs: list[dict[str, Any]] = []
    try:
        declared_defs = json.loads(env["variables_json"] or "[]")
    except (TypeError, ValueError, KeyError):
        declared_defs = []
    declared_order = [item["name"] for item in declared_defs if isinstance(item, dict) and item.get("name")]
    declared_secret = {item["name"] for item in declared_defs if isinstance(item, dict) and item.get("secret")}
    all_keys = list(dict.fromkeys([*declared_order, *variables.keys()]))
    var_items: list[dict[str, Any]] = []
    for key in all_keys:
        is_sec = key in secret_set or key in declared_secret or _is_sensitive_name(key)
        raw_val = variables.get(key)
        configured = isinstance(raw_val, str) and bool(raw_val.strip())
        if is_sec:
            var_items.append({
                "name": key,
                "secret": True,
                "configured": configured,
                "value": None,
                "masked": _mask_secret_value(raw_val) if configured else "未配置",
            })
        else:
            val_str = str(raw_val or "")
            redacted = redact_text(val_str, secret_values)
            var_items.append({
                "name": key,
                "secret": False,
                "configured": bool(val_str.strip()),
                "value": redacted,
                "masked": None,
            })

    return {
        "isSnapshot": is_snapshot,
        "environmentId": env["id"] if "id" in env.keys() else None,
        "environmentName": env["name"],
        "baseUrl": env["base_url"],
        "authType": auth_type,
        "timeoutSec": timeout_seconds,
        "account": account_info,
        "password": password_info,
        "authSummary": {
            "mode": auth_type,
            "autoLoginExecuted": bool(needs_login),
            "autoLoginPath": login_path if needs_login else None,
            "tokenConfigured": token_configured,
            "tokenSource": token_source,
            "apiKeyName": auth.get("apiKeyName") if auth_type in ("api_key_header", "api_key_query") else None,
            "apiKeyConfigured": bool(auth.get("apiKey")) if auth_type in ("api_key_header", "api_key_query") else False,
            "tokenUrl": auth.get("tokenUrl") if auth_type == "oauth2" else None,
        },
        "variables": var_items,
    }


def build_fallback_execution_context(connection, project_id: str, environment_name: str) -> dict[str, Any] | None:
    """Build a read-only fallback context from current environment config for legacy runs without context_json."""
    env = connection.execute(
        "SELECT * FROM environments WHERE project_id=? AND name=? ORDER BY is_active DESC LIMIT 1",
        (project_id, environment_name),
    ).fetchone()
    if not env:
        return None
    secret_rows = connection.execute(
        "SELECT kind, key_name FROM environment_secrets WHERE environment_id=?",
        (env["id"],),
    ).fetchall()
    stored_auth_keys = {row["key_name"] for row in secret_rows if row["kind"] == "auth"}
    stored_var_keys = {row["key_name"] for row in secret_rows if row["kind"] == "variable"}

    try:
        declared_defs = json.loads(env["variables_json"] or "[]")
    except (TypeError, ValueError):
        declared_defs = []

    non_secret_vars: dict[str, str] = {}
    declared_secret: set[str] = set()
    for item in declared_defs:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        if item.get("secret"):
            declared_secret.add(name)
        else:
            non_secret_vars[name] = str(item.get("value") or "")

    auth_type = str(env["auth_type"] or "none")
    account_info: dict[str, Any] = {"configured": False, "value": None, "masked": None, "source": None, "secret": False}
    password_info: dict[str, Any] = {"configured": False, "masked": None, "source": None}

    for key in ACCOUNT_VAR_CANDIDATES:
        val = non_secret_vars.get(key, "")
        if val.strip() and not _is_sensitive_name(key):
            account_info = {"configured": True, "value": val, "masked": None, "source": key, "secret": False}
            break
    if not account_info["configured"]:
        for key in ACCOUNT_VAR_CANDIDATES:
            if key in stored_var_keys:
                account_info = {"configured": True, "value": None, "masked": "已托管密钥（已脱敏）", "source": key, "secret": True}
                break

    for key in PASSWORD_VAR_CANDIDATES:
        if key in stored_var_keys:
            password_info = {"configured": True, "masked": "••••••••（已托管密钥，已脱敏）", "source": key}
            break
        val = non_secret_vars.get(key, "")
        if val.strip():
            password_info = {"configured": True, "masked": _mask_secret_value(val), "source": key}
            break
    if not password_info["configured"] and auth_type == "basic" and "password" in stored_auth_keys:
        password_info = {"configured": True, "masked": "••••••••（已托管密钥，已脱敏）", "source": "basic.password"}

    var_items: list[dict[str, Any]] = []
    for item in declared_defs:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        key = str(item["name"])
        is_sec = bool(item.get("secret")) or _is_sensitive_name(key)
        if is_sec:
            if key in stored_var_keys:
                var_items.append({"name": key, "secret": True, "configured": True, "value": None, "masked": "已托管密钥（已脱敏）"})
            elif not item.get("secret") and non_secret_vars.get(key, "").strip():
                var_items.append({"name": key, "secret": True, "configured": True, "value": None, "masked": _mask_secret_value(non_secret_vars[key])})
            else:
                var_items.append({"name": key, "secret": True, "configured": False, "value": None, "masked": "运行时会话提供（未保存快照）"})
        else:
            val = non_secret_vars.get(key, "")
            var_items.append({"name": key, "secret": False, "configured": bool(val.strip()), "value": val, "masked": None})

    return {
        "isSnapshot": False,
        "environmentId": env["id"],
        "environmentName": env["name"],
        "baseUrl": env["base_url"],
        "authType": auth_type,
        "timeoutSec": 10,
        "account": account_info,
        "password": password_info,
        "authSummary": {
            "mode": auth_type,
            "autoLoginExecuted": False,
            "autoLoginPath": None,
            "tokenConfigured": TOKEN_VARIABLE in stored_var_keys or "token" in stored_auth_keys,
            "tokenSource": "env_variable" if TOKEN_VARIABLE in stored_var_keys else ("auth_config" if "token" in stored_auth_keys else "none"),
            "apiKeyName": None,
            "apiKeyConfigured": "apiKey" in stored_auth_keys,
            "tokenUrl": None,
        },
        "variables": var_items,
    }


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


def run_wire(row, fallback_context: dict[str, Any] | None = None) -> dict[str, Any]:
    results = json.loads(row["results_json"])
    first_result = results[0] if results else {}
    for result in results:
        add_report_diagnostics(result)
    execution_context = None
    if "context_json" in row.keys() and row["context_json"]:
        try:
            execution_context = json.loads(row["context_json"])
        except (TypeError, ValueError):
            execution_context = None
    if execution_context is None and fallback_context is not None:
        execution_context = fallback_context
    wire = {**run_summary_wire(row, first_result.get("name"), first_result.get("method")), "results": results}
    if execution_context is not None:
        wire["executionContext"] = execution_context
    return wire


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


_PRIMARY_LOGIN_PATH = re.compile(r"^/(?:api(?:/v\d+)?/)?(?:auth/)?(?:login|sign-in|signin)/?$", re.IGNORECASE)


def _select_login_definition(
    definitions: list[tuple[str, dict[str, Any]]],
    target_paths: list[str],
) -> tuple[str, dict[str, Any]] | None:
    if len(definitions) == 1:
        return definitions[0]
    if not definitions:
        return None
    # 1. If all target requests share a subsystem prefix matching a dedicated login endpoint
    #    (e.g. /api/logistics/* -> /api/logistics/login or /api/admin/* -> /api/admin/login), pick it.
    clean_targets = [p for p in target_paths if isinstance(p, str) and p.startswith("/")]
    if clean_targets:
        prefix_matches = []
        for path, schema in definitions:
            parent = path.rstrip("/").rsplit("/", 1)[0]
            if parent and parent not in {"", "/api", "/auth", "/api/auth"}:
                if all(tp == parent or tp.startswith(parent + "/") for tp in clean_targets):
                    prefix_matches.append((path, schema))
        if len(prefix_matches) == 1:
            return prefix_matches[0]
    # 2. Otherwise prefer the primary/standard auth login path (e.g. /api/auth/login, /auth/login, /login)
    #    over subsystem login routes such as /api/logistics/login.
    primary = [item for item in definitions if _PRIMARY_LOGIN_PATH.fullmatch(item[0])]
    if len(primary) == 1:
        return primary[0]
    return None


def login_endpoint_for_run(connection, requests):
    candidates = []
    paths_by_spec: dict[Any, list[str]] = {}
    for step in requests:
        spec_id = step["authSpecId"]
        paths_by_spec.setdefault(spec_id, [])
        if step.get("path"):
            paths_by_spec[spec_id].append(str(step["path"]))

    for spec_id in sorted(paths_by_spec):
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
        chosen = _select_login_definition(definitions, paths_by_spec[spec_id])
        if chosen is None:
            raise HTTPException(422, f"自动登录未执行：接口文档未找到唯一的 JSON 登录接口，请在环境中填写 {TOKEN_VARIABLE}")
        candidates.append(chosen)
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
    env_snapshot: dict[str, Any]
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
        env_snapshot={
            "id": env["id"],
            "name": env["name"],
            "base_url": env["base_url"],
            "auth_type": env["auth_type"],
            "variables_json": env["variables_json"],
        },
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

    execution_context = build_run_execution_context(
        prepared.env_snapshot,
        variables=variables,
        secret_names=secret_names,
        auth=prepared.auth,
        timeout_seconds=prepared.timeout_seconds,
        needs_login=prepared.needs_login,
        login_path=prepared.login_path,
        has_token=bool(token),
        is_snapshot=True,
    )
    env_payload = {
        "base_url": prepared.base_url,
        "auth": prepared.auth,
        "variables": variables,
        "secret_variables": secret_names,
        "timeout": prepared.timeout_seconds,
        "execution_context": execution_context,
    }
    return env_payload, token

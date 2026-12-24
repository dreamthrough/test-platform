"""OpenAPI / Swagger 2.0 parsing, schema resolution, endpoint extraction, and seed helpers."""
from __future__ import annotations

import json
import re
import uuid
from html.parser import HTMLParser
from typing import Any

import httpx
import yaml
from pydantic import BaseModel

from ..runtime import rt

MAX_SPEC_BYTES = 5 * 1024 * 1024
PARAMETER_SCHEMA_KEYS = {
    "type", "format", "title", "description", "default", "enum", "const",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minLength", "maxLength", "pattern", "minItems", "maxItems", "uniqueItems",
    "multipleOf", "nullable", "readOnly", "writeOnly",
}
REQUEST_MEDIA_PRIORITY = (
    "application/json",
    "application/*+json",
    "application/x-www-form-urlencoded",
    "multipart/form-data",
)


def seed_sample_spec(connection, project_id: str = "default") -> None:
    document = {
        "openapi": "3.0.3",
        "info": {"title": "订单服务示例接口", "version": "1.0.0"},
        "servers": [{"url": "https://api.test.example.com"}],
        "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
        "paths": {
            "/api/auth/login": {"post": {"tags": ["账号"], "summary": "用户登录", "operationId": "login", "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "required": ["account", "password"], "properties": {"account": {"type": "string", "example": "tester@example.com"}, "password": {"type": "string", "example": "test-password"}}}}}}, "responses": {"200": {"description": "登录成功"}, "401": {"description": "认证失败"}}}},
            "/api/products": {"get": {"tags": ["商品"], "summary": "查询商品列表", "operationId": "listProducts", "security": [{"bearerAuth": []}], "parameters": [{"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "default": 20}}], "responses": {"200": {"description": "商品列表"}, "401": {"description": "未授权"}}}},
            "/api/cart/items": {"post": {"tags": ["购物车"], "summary": "添加购物车商品", "operationId": "addCartItem", "security": [{"bearerAuth": []}], "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "required": ["product_id", "quantity"], "properties": {"product_id": {"type": "integer", "example": 101}, "quantity": {"type": "integer", "minimum": 1, "example": 2}}}}}}, "responses": {"201": {"description": "添加成功"}, "400": {"description": "参数错误"}, "401": {"description": "未授权"}}}},
            "/api/cart": {"get": {"tags": ["购物车"], "summary": "查看购物车", "operationId": "getCart", "security": [{"bearerAuth": []}], "responses": {"200": {"description": "购物车内容"}, "401": {"description": "未授权"}}}},
            "/api/orders": {"post": {"tags": ["订单"], "summary": "创建订单", "operationId": "createOrder", "security": [{"bearerAuth": []}], "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object", "required": ["address_id"], "properties": {"address_id": {"type": "integer", "example": 501}, "remark": {"type": "string", "example": "测试订单"}}}}}}, "responses": {"201": {"description": "订单已创建"}, "400": {"description": "订单参数错误"}, "401": {"description": "未授权"}}}},
        },
    }
    spec_id = connection.execute(
        "INSERT INTO specs(project_id, title, source_label, source_type, imported_at, raw_json) VALUES(?,?,?,?,?,?) RETURNING id",
        (project_id, "订单服务示例接口", "演示定义 · 可替换", "sample", rt.now(), json.dumps(document, ensure_ascii=False)),
    ).fetchone()[0]
    persist_endpoints(connection, spec_id, document, project_id=project_id)


def parse_document(raw: bytes, filename: str = "openapi.json") -> dict[str, Any]:
    if len(raw) > MAX_SPEC_BYTES:
        raise ValueError("接口文档超过 5 MB 限制")
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as error:
        raise ValueError(f"YAML 解析失败：{error}") from error
    if not isinstance(parsed, dict):
        raise ValueError("文档根节点必须是 JSON/YAML 对象")
    if not isinstance(parsed.get("paths"), dict):
        raise ValueError("未找到 paths。请提供 OpenAPI/Swagger 定义，而不是普通 HTML 文档")
    version = str(parsed.get("openapi") or parsed.get("swagger") or "")
    if not version.startswith(("3.", "2.")):
        raise ValueError("仅支持 OpenAPI 3.x 与 Swagger 2.0")
    return parsed


def infer_document_format(raw: bytes, filename: str = "", content_type: str = "") -> str:
    normalized_name = filename.lower()
    normalized_type = content_type.split(";", 1)[0].strip().lower()
    if normalized_name.endswith(".json") or "json" in normalized_type:
        return "json"
    if normalized_name.endswith((".yaml", ".yml")) or "yaml" in normalized_type:
        return "yaml"
    prefix = raw.removeprefix(b"\xef\xbb\xbf").lstrip()
    return "json" if prefix.startswith((b"{", b"[")) else "yaml"


def source_media_type(source_format: str | None) -> str:
    return "application/json" if source_format == "json" else "application/yaml"


def preferred_request_media(content: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if not content:
        return "", {}
    for media_type in REQUEST_MEDIA_PRIORITY:
        if media_type == "application/*+json":
            match = next((name for name in content if name.lower().endswith("+json")), None)
        else:
            match = next((name for name in content if name.lower() == media_type), None)
        if match is not None and isinstance(content.get(match), dict):
            return match, content[match]
    name, media = next(iter(content.items()))
    return name, media if isinstance(media, dict) else {}


def imported_parameter_schema(parameter: dict[str, Any], document: dict[str, Any]) -> dict[str, Any]:
    schema = parameter.get("schema")
    if not schema and isinstance(parameter.get("content"), dict) and parameter["content"]:
        _, media = preferred_request_media(parameter["content"])
        schema = media.get("schema")
    if not schema:
        schema = {key: parameter[key] for key in PARAMETER_SCHEMA_KEYS if key in parameter}
    resolved = resolve_schema(schema or {}, document)
    if not isinstance(resolved, dict):
        resolved = {}
    if parameter.get("description") and not resolved.get("description"):
        resolved["description"] = parameter["description"]
    if parameter.get("example") is not None and "example" not in resolved:
        resolved["example"] = parameter["example"]
    elif isinstance(parameter.get("examples"), dict) and "example" not in resolved:
        for ex in parameter["examples"].values():
            if isinstance(ex, dict) and "value" in ex:
                resolved["example"] = ex["value"]
                break
    return resolved


def _canonical_env_var_name(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", (raw or "").strip()).strip("_").lower()
    if not cleaned:
        return "api_key"
    if not re.match(r"^[a-z_]", cleaned):
        cleaned = "var_" + cleaned
    return cleaned[:64]


def analyze_spec_auth_requirements(
    document: dict[str, Any],
    *,
    active_env: dict[str, Any] | None = None,
    configured_secret_vars: set[str] | None = None,
    configured_auth_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Inspect OpenAPI securitySchemes, operation security, and login routes to identify prerequisite env variables."""
    schemes_map = security_schemes_from_document(document)
    root_security = document.get("security")
    scheme_counts: dict[str, int] = {}
    login_endpoints: list[str] = []
    admin_endpoint_count = 0

    for path, path_item in (document.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        is_admin_path = bool(re.search(r"(?:^|/)admin(?:/|$)", str(path), re.IGNORECASE))
        for method in ("get", "post", "put", "patch", "delete", "head", "options"):
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            if is_admin_path:
                admin_endpoint_count += 1
            sec = op.get("security")
            if sec is None:
                sec = root_security
            sec_names: list[str] = []
            if isinstance(sec, list):
                for entry in sec:
                    if isinstance(entry, dict):
                        for name in entry.keys():
                            if name not in sec_names:
                                sec_names.append(name)
            for name in sec_names:
                scheme_counts[name] = scheme_counts.get(name, 0) + 1
            if (
                method == "post"
                and not sec_names
                and re.fullmatch(r"/(?:[^/?#]+/)*(?:login|sign-in|signin)/?", str(path), re.IGNORECASE)
            ):
                if str(path) not in login_endpoints:
                    login_endpoints.append(str(path))

    env_vars = list((active_env or {}).get("variables") or [])
    secret_set = set(configured_secret_vars or ())
    auth_keys = set(configured_auth_keys or ())
    env_by_lower: dict[str, dict[str, Any]] = {
        str(v.get("name") or "").lower(): v for v in env_vars if isinstance(v, dict) and v.get("name")
    }

    def _var_status(candidates: list[str]) -> tuple[str, str | None]:
        placeholder_match: str | None = None
        for cand in candidates:
            item = env_by_lower.get(cand.lower())
            if not item:
                continue
            real_name = str(item["name"])
            if item.get("secret"):
                if real_name in secret_set or item.get("hasSecret"):
                    return "configured", real_name
                if placeholder_match is None:
                    placeholder_match = real_name
            else:
                if str(item.get("value") or "").strip():
                    return "configured", real_name
                if placeholder_match is None:
                    placeholder_match = real_name
        if placeholder_match is not None:
            return "placeholder", placeholder_match
        return "missing", None

    all_scheme_names = list(dict.fromkeys([*scheme_counts.keys(), *schemes_map.keys()]))
    detected_schemes: list[dict[str, Any]] = []
    missing_variables: list[dict[str, Any]] = []
    placeholder_variables: list[dict[str, Any]] = []
    seen_missing_names: set[str] = set()
    seen_placeholder_names: set[str] = set()

    primary_login = next(
        (p for p in login_endpoints if re.fullmatch(r"^/(?:api(?:/v\d+)?/)?(?:auth/)?(?:login|sign-in|signin)/?$", p, re.IGNORECASE)),
        login_endpoints[0] if login_endpoints else None,
    )

    has_bearer = False
    has_basic = False
    has_oauth2 = False
    first_api_key_in: str | None = None

    for name in all_scheme_names:
        ep_count = scheme_counts.get(name, 0)
        if ep_count == 0 and name not in schemes_map:
            continue
        raw = schemes_map.get(name) if isinstance(schemes_map.get(name), dict) else {}
        raw_type = str(raw.get("type") or "").lower()
        raw_scheme = str(raw.get("scheme") or "").lower()
        desc = str(raw.get("description") or "").strip()[:180]

        if (raw_type == "http" and raw_scheme == "bearer") or (not raw_type and "bearer" in name.lower()):
            has_bearer = True
            token_status, token_match = _var_status(["access_token", "bearer_token", "token"])
            if token_status != "configured" and "token" in auth_keys:
                token_status, token_match = "configured", "auth.token"
            acc_status, acc_match = _var_status(["login_account", "account", "username", "email", "phone", "mobile"])
            pwd_status, pwd_match = _var_status(["login_password", "password", "passwd"])

            vars_info = [
                {
                    "name": "login_account",
                    "secret": False,
                    "purpose": f"自动登录账号（POST {primary_login}）" if primary_login else "Bearer 自动登录账号",
                    "status": acc_status,
                    "matchedBy": acc_match,
                    "scheme": name,
                },
                {
                    "name": "login_password",
                    "secret": True,
                    "purpose": f"自动登录密码（POST {primary_login}）" if primary_login else "Bearer 自动登录密码",
                    "status": pwd_status,
                    "matchedBy": pwd_match,
                    "scheme": name,
                },
                {
                    "name": "access_token",
                    "secret": True,
                    "purpose": "Bearer 访问令牌（可留空由登录凭据自动获取）",
                    "status": token_status,
                    "matchedBy": token_match,
                    "scheme": name,
                },
            ]
            detected_schemes.append({
                "name": name,
                "kind": "bearer",
                "endpointCount": ep_count,
                "description": desc,
                "variables": vars_info,
            })
            for v in vars_info:
                if v["status"] == "missing" and v["name"] not in seen_missing_names:
                    seen_missing_names.add(v["name"])
                    missing_variables.append(v)
                elif v["status"] == "placeholder" and v["name"] not in seen_placeholder_names:
                    seen_placeholder_names.add(v["name"])
                    placeholder_variables.append(v)

        elif raw_type == "apikey" and raw.get("name"):
            param_name = str(raw["name"]).strip()
            location = str(raw.get("in") or "header").lower()
            if first_api_key_in is None and location in {"header", "query"}:
                first_api_key_in = location
            var_name = _canonical_env_var_name(param_name)
            scheme_var_alias = _canonical_env_var_name(name)
            suffix_candidates = [var_name, param_name, scheme_var_alias]
            if var_name.startswith("x_"):
                suffix_candidates.append(var_name[2:])
            key_status, key_match = _var_status(list(dict.fromkeys(suffix_candidates)))
            if key_status != "configured" and "apiKey" in auth_keys:
                key_status, key_match = "configured", "auth.apiKey"
            v_info = {
                "name": var_name,
                "secret": True,
                "purpose": f"{name}（{location}: {param_name}）",
                "status": key_status,
                "matchedBy": key_match,
                "scheme": name,
                "in": location,
                "paramName": param_name,
            }
            detected_schemes.append({
                "name": name,
                "kind": "apiKey",
                "in": location,
                "paramName": param_name,
                "endpointCount": ep_count,
                "description": desc,
                "variables": [v_info],
            })
            if key_status == "missing" and var_name not in seen_missing_names:
                seen_missing_names.add(var_name)
                missing_variables.append(v_info)
            elif key_status == "placeholder" and var_name not in seen_placeholder_names:
                seen_placeholder_names.add(var_name)
                placeholder_variables.append(v_info)

        elif raw_type == "http" and raw_scheme == "basic":
            has_basic = True
            u_status = "configured" if "username" in auth_keys else "missing"
            p_status = "configured" if "password" in auth_keys else "missing"
            detected_schemes.append({
                "name": name,
                "kind": "basic",
                "endpointCount": ep_count,
                "description": desc,
                "variables": [
                    {"name": "basic.username", "secret": False, "purpose": "Basic Auth 用户名（在环境认证中配置）", "status": u_status, "matchedBy": "auth.username" if u_status == "configured" else None, "scheme": name, "authField": True},
                    {"name": "basic.password", "secret": True, "purpose": "Basic Auth 密码（在环境认证中配置）", "status": p_status, "matchedBy": "auth.password" if p_status == "configured" else None, "scheme": name, "authField": True},
                ],
            })

        elif raw_type == "oauth2":
            has_oauth2 = True
            c_status = "configured" if ("clientId" in auth_keys and "clientSecret" in auth_keys) else "missing"
            detected_schemes.append({
                "name": name,
                "kind": "oauth2",
                "endpointCount": ep_count,
                "description": desc,
                "variables": [
                    {"name": "oauth2.credentials", "secret": True, "purpose": "OAuth 2.0 Client ID / Secret / Token URL（在环境认证中配置）", "status": c_status, "matchedBy": "auth.oauth2" if c_status == "configured" else None, "scheme": name, "authField": True},
                ],
            })

    if has_bearer:
        recommended_auth = "bearer"
    elif has_oauth2:
        recommended_auth = "oauth2"
    elif has_basic:
        recommended_auth = "basic"
    elif first_api_key_in == "header":
        recommended_auth = "api_key_header"
    elif first_api_key_in == "query":
        recommended_auth = "api_key_query"
    else:
        recommended_auth = "none"

    active_auth_type = str((active_env or {}).get("authType") or "none")
    auth_type_mismatch = bool(active_env and recommended_auth != "none" and active_auth_type == "none")

    notes: list[str] = []
    if admin_endpoint_count > 0 and has_bearer:
        notes.append(f"包含 {admin_endpoint_count} 个后台管理接口（/admin/），普通用户账号可能触发 403，调试时可使用「Authorize」临时切换管理员 Token 或新增管理员环境。")
    if len(login_endpoints) > 1:
        notes.append(f"检测到 {len(login_endpoints)} 个登录接口（{'、'.join(login_endpoints[:3])}），自动登录将优先选用主登录路由 {primary_login}。")

    return {
        "recommendedAuthType": recommended_auth,
        "activeEnvironmentId": (active_env or {}).get("id"),
        "activeEnvironmentName": (active_env or {}).get("name"),
        "activeAuthType": active_auth_type,
        "authTypeMismatch": auth_type_mismatch,
        "loginEndpoints": login_endpoints,
        "adminEndpointCount": admin_endpoint_count,
        "schemes": detected_schemes,
        "missingVariables": missing_variables,
        "placeholderVariables": placeholder_variables,
        "notes": notes,
    }


def persist_endpoints(connection, spec_id: int, document: dict[str, Any], *, project_id: str | None = None) -> int:
    if project_id is None:
        spec_row = connection.execute("SELECT project_id FROM specs WHERE id=?", (spec_id,)).fetchone()
        project_id = spec_row["project_id"] if spec_row else "default"
    count = 0
    base_path = document.get("basePath", "") if document.get("swagger") else ""
    doc_info = document.get("info") if isinstance(document.get("info"), dict) else {}
    doc_servers = document.get("servers") if isinstance(document.get("servers"), list) else []
    for path, original_path_item in document.get("paths", {}).items():
        if not isinstance(original_path_item, dict):
            continue
        path_item = resolve_schema(original_path_item, document)
        for method, operation in path_item.items():
            method = method.lower()
            if method not in {"get", "post", "put", "patch", "delete", "head", "options"} or not isinstance(operation, dict):
                continue
            original_operation = original_path_item.get(method) if isinstance(original_path_item.get(method), dict) else operation
            tags = operation.get("tags") or []
            security = operation["security"] if "security" in operation else document.get("security", [])
            security_names = [name for item in (security or []) for name in (item.keys() if isinstance(item, dict) else [])]
            merged_params = {}
            for parameter in [*(path_item.get("parameters") or []), *(operation.get("parameters") or [])]:
                parameter = resolve_schema(parameter, document)
                if isinstance(parameter, dict):
                    merged_params[(parameter.get("name"), parameter.get("in"))] = parameter
            params = list(merged_params.values())
            body = resolve_schema(operation.get("requestBody"), document)
            if not body and document.get("swagger"):
                body_params = [item for item in params if item.get("in") == "body"]
                if body_params:
                    body = {
                        "required": body_params[0].get("required", False),
                        "description": body_params[0].get("description", ""),
                        "content": {"application/json": {"schema": body_params[0].get("schema", {})}},
                    }
                    merged_params = {key: item for key, item in merged_params.items() if item.get("in") != "body"}
                else:
                    form_params = [item for item in params if item.get("in") == "formData"]
                    if form_params:
                        properties = {}
                        required = []
                        for parameter in form_params:
                            name = parameter.get("name")
                            if not name:
                                continue
                            field_schema = imported_parameter_schema(parameter, document)
                            properties[name] = field_schema
                            if parameter.get("required"):
                                required.append(name)
                        media_type = "multipart/form-data" if any(
                            item.get("type") == "file" or (item.get("schema") or {}).get("format") == "binary"
                            for item in form_params
                        ) else "application/x-www-form-urlencoded"
                        form_schema = {"type": "object", "properties": properties}
                        if required:
                            form_schema["required"] = required
                        body = {
                            "required": bool(required),
                            "content": {media_type: {"schema": form_schema}},
                            "schema": form_schema,
                            "mediaType": media_type,
                        }
                        merged_params = {key: item for key, item in merged_params.items() if item.get("in") != "formData"}
            if body:
                content = body.get("content", {})
                media_type, media = preferred_request_media(content)
                resolved_body_schema = resolve_schema(media.get("schema", body.get("schema", {})), document)
                if isinstance(resolved_body_schema, dict) and "example" not in resolved_body_schema:
                    if media.get("example") is not None:
                        resolved_body_schema = {**resolved_body_schema, "example": media["example"]}
                    elif isinstance(media.get("examples"), dict):
                        for ex in media["examples"].values():
                            if isinstance(ex, dict) and "value" in ex:
                                resolved_body_schema = {**resolved_body_schema, "example": ex["value"]}
                                break
                body = {
                    **body,
                    "required": body.get("required", False),
                    "mediaType": body.get("mediaType") or media_type,
                    "schema": resolved_body_schema,
                }
                if media.get("example") is not None and "example" not in body:
                    body["example"] = media["example"]
                if isinstance(media.get("examples"), dict) and "examples" not in body:
                    body["examples"] = media["examples"]
            params = []
            for parameter in merged_params.values():
                normalized = {**parameter}
                normalized["schema"] = imported_parameter_schema(normalized, document)
                params.append(normalized)
            responses = resolve_schema(operation.get("responses", {}), document)
            endpoint_id = f"{spec_id}:{method.upper()}:{path}"
            full_path = f"{base_path.rstrip('/')}{path}" if base_path else path
            op_servers = operation.get("servers") or path_item.get("servers") or doc_servers
            op_description = (operation.get("description") or path_item.get("description") or "").strip()
            raw_definition = {
                "basePath": base_path,
                "path": path,
                "method": method.upper(),
                "pathItem": original_path_item,
                "operation": original_operation,
                "description": op_description,
                "deprecated": bool(operation.get("deprecated", False)),
                "servers": op_servers if isinstance(op_servers, list) else [],
                "externalDocs": operation.get("externalDocs") or document.get("externalDocs"),
                "docInfo": {
                    "title": doc_info.get("title"),
                    "version": doc_info.get("version"),
                },
            }
            connection.execute(
                """INSERT INTO endpoints
                (id, project_id, spec_id, method, path, summary, operation_id, tags_json, security_json, params_json, body_json,
                 responses_json, raw_definition_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (id) DO UPDATE SET
                    project_id=excluded.project_id,
                    spec_id=excluded.spec_id,
                    method=excluded.method,
                    path=excluded.path,
                    summary=excluded.summary,
                    operation_id=excluded.operation_id,
                    tags_json=excluded.tags_json,
                    security_json=excluded.security_json,
                    params_json=excluded.params_json,
                    body_json=excluded.body_json,
                    responses_json=excluded.responses_json,
                    raw_definition_json=excluded.raw_definition_json""",
                (endpoint_id, project_id, spec_id, method.upper(), full_path, operation.get("summary", ""), operation.get("operationId"),
                 json.dumps(tags, ensure_ascii=False), json.dumps(security_names, ensure_ascii=False),
                 json.dumps(params, ensure_ascii=False), json.dumps(body, ensure_ascii=False) if body else None,
                 json.dumps(responses, ensure_ascii=False), json.dumps(raw_definition, ensure_ascii=False)),
            )
            connection.execute(
                "INSERT INTO spec_endpoints(spec_id,endpoint_id) VALUES(?,?) ON CONFLICT (spec_id, endpoint_id) DO NOTHING",
                (spec_id, endpoint_id),
            )
            count += 1
    if count == 0:
        raise ValueError("文档中没有可识别的 HTTP 操作")
    return count


def resolve_schema(schema: Any, document: dict[str, Any], seen: set[str] | None = None) -> Any:
    if isinstance(schema, list):
        return [resolve_schema(item, document, seen) for item in schema]
    if not isinstance(schema, dict):
        return schema
    seen = set(seen or ())
    reference = schema.get("$ref")
    if reference and reference not in seen:
        parts = [part.replace("~1", "/").replace("~0", "~") for part in reference.lstrip("#/").split("/")]
        target: Any = document
        for part in parts:
            target = target.get(part, {}) if isinstance(target, dict) else {}
        if isinstance(target, dict):
            return resolve_schema({**target, **{key: value for key, value in schema.items() if key != "$ref"}}, document, seen | {reference})
    resolved = {key: resolve_schema(value, document, seen) for key, value in schema.items() if key != "$ref"}
    return resolved


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def endpoint_signature(row) -> tuple[Any, ...]:
    return (
        row["method"], row["path"], row["summary"], row["operation_id"],
        canonical_json(json.loads(row["tags_json"])), canonical_json(json.loads(row["security_json"])),
        canonical_json(json.loads(row["params_json"])),
        canonical_json(json.loads(row["body_json"])) if row["body_json"] else "null",
        canonical_json(json.loads(row["responses_json"])),
    )


def _merge_endpoint_group(connection, duplicates: list[Any]) -> int:
    if len(duplicates) < 2:
        return 0
    keep = max(duplicates, key=lambda row: (row["spec_id"], row["id"]))
    removed = 0
    for duplicate in duplicates:
        old_id = duplicate["id"]
        if old_id == keep["id"]:
            continue
        for link in connection.execute("SELECT spec_id FROM spec_endpoints WHERE endpoint_id=?", (old_id,)).fetchall():
            connection.execute(
                "INSERT INTO spec_endpoints(spec_id,endpoint_id) VALUES(?,?) ON CONFLICT (spec_id, endpoint_id) DO NOTHING",
                (link["spec_id"], keep["id"]),
            )
        connection.execute("DELETE FROM spec_endpoints WHERE endpoint_id=?", (old_id,))
        connection.execute("UPDATE cases SET endpoint_id=? WHERE endpoint_id=?", (keep["id"], old_id))
        connection.execute("UPDATE case_drafts SET endpoint_id=? WHERE endpoint_id=?", (keep["id"], old_id))
        for flow in connection.execute("SELECT id,endpoint_ids_json FROM flows").fetchall():
            endpoint_ids = json.loads(flow["endpoint_ids_json"])
            if old_id in endpoint_ids:
                connection.execute(
                    "UPDATE flows SET endpoint_ids_json=? WHERE id=?",
                    (json.dumps([keep["id"] if item == old_id else item for item in endpoint_ids]), flow["id"]),
                )
        connection.execute("DELETE FROM endpoints WHERE id=?", (old_id,))
        removed += 1
    return removed


def deduplicate_endpoints(connection, project_id: str | None = None) -> int:
    if project_id is not None:
        rows = connection.execute(
            "SELECT * FROM endpoints WHERE project_id=? ORDER BY spec_id,id", (project_id,)
        ).fetchall()
    else:
        rows = connection.execute("SELECT * FROM endpoints ORDER BY spec_id,id").fetchall()
    groups: dict[tuple[Any, ...], list[Any]] = {}
    for row in rows:
        connection.execute(
            "INSERT INTO spec_endpoints(spec_id,endpoint_id) VALUES(?,?) ON CONFLICT (spec_id, endpoint_id) DO NOTHING",
            (row["spec_id"], row["id"]),
        )
        groups.setdefault((row["project_id"], *endpoint_signature(row)), []).append(row)

    removed = 0
    for duplicates in groups.values():
        removed += _merge_endpoint_group(connection, duplicates)

    # Second pass: when the same spec title is re-imported with updated definitions for the same (method, path),
    # supersede the older version's endpoint row so stale duplicate routes do not accumulate.
    spec_titles = {
        row["id"]: (row["title"], row["source_type"])
        for row in connection.execute(
            "SELECT id, title, source_type FROM specs" + (" WHERE project_id=?" if project_id is not None else ""),
            (project_id,) if project_id is not None else (),
        ).fetchall()
    }
    remaining = connection.execute(
        "SELECT * FROM endpoints" + (" WHERE project_id=?" if project_id is not None else "") + " ORDER BY spec_id,id",
        (project_id,) if project_id is not None else (),
    ).fetchall()
    by_same_title_route: dict[tuple[Any, ...], list[Any]] = {}
    for row in remaining:
        title, source_type = spec_titles.get(row["spec_id"], ("", ""))
        if title:
            by_same_title_route.setdefault((row["project_id"], title, row["method"], row["path"]), []).append(row)
    for duplicates in by_same_title_route.values():
        removed += _merge_endpoint_group(connection, duplicates)
    return removed


def security_schemes_from_document(document: Any) -> dict[str, Any]:
    schemes: dict[str, Any] = {}
    if not isinstance(document, dict):
        return schemes
    components = document.get("components")
    for source in (
        components.get("securitySchemes") if isinstance(components, dict) else None,
        document.get("securityDefinitions"),
    ):
        if isinstance(source, dict):
            schemes.update(source)
    return schemes


def endpoint_auth_schemes(security_names: list[str], schemes: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    source = schemes if isinstance(schemes, dict) else {}
    items: list[dict[str, Any]] = []
    for name in security_names:
        scheme = source.get(name)
        item: dict[str, Any] = {"name": name}
        if isinstance(scheme, dict):
            for key, value in (
                ("type", scheme.get("type")),
                ("scheme", scheme.get("scheme")),
                ("in", scheme.get("in")),
                ("paramName", scheme.get("name")),
                ("bearerFormat", scheme.get("bearerFormat")),
                ("description", scheme.get("description")),
            ):
                if isinstance(value, str) and value.strip():
                    item[key] = value
        items.append(item)
    return items


def decode_endpoint(row, auth_schemes: dict[str, Any] | None = None) -> dict[str, Any]:
    security = json.loads(row["security_json"])
    body = json.loads(row["body_json"]) if row["body_json"] else None
    raw_def: dict[str, Any] = {}
    if "raw_definition_json" in row.keys() and row["raw_definition_json"]:
        try:
            parsed_raw = json.loads(row["raw_definition_json"])
            if isinstance(parsed_raw, dict):
                raw_def = parsed_raw
        except (TypeError, ValueError):
            raw_def = {}
    raw_op = raw_def.get("operation") if isinstance(raw_def.get("operation"), dict) else {}
    raw_path_item = raw_def.get("pathItem") if isinstance(raw_def.get("pathItem"), dict) else {}
    description = str(
        raw_def.get("description")
        or raw_op.get("description")
        or raw_path_item.get("description")
        or ""
    ).strip()
    deprecated = bool(raw_def.get("deprecated") or raw_op.get("deprecated"))
    servers = raw_def.get("servers") if isinstance(raw_def.get("servers"), list) else (
        raw_op.get("servers") if isinstance(raw_op.get("servers"), list) else []
    )
    external_docs = raw_def.get("externalDocs") or raw_op.get("externalDocs")
    doc_info = raw_def.get("docInfo") if isinstance(raw_def.get("docInfo"), dict) else {}
    content_types = (
        list(body["content"].keys())
        if isinstance(body, dict) and isinstance(body.get("content"), dict)
        else ([body["mediaType"]] if isinstance(body, dict) and body.get("mediaType") else [])
    )
    decoded: dict[str, Any] = {
        "id": row["id"], "specId": row["spec_id"], "method": row["method"], "path": row["path"],
        "summary": row["summary"], "description": description, "deprecated": deprecated,
        "operationId": row["operation_id"], "tags": json.loads(row["tags_json"]),
        "security": security, "authSchemes": endpoint_auth_schemes(security, auth_schemes),
        "params": json.loads(row["params_json"]),
        "body": body,
        "responses": json.loads(row["responses_json"]),
    }
    if servers:
        decoded["servers"] = servers
    if isinstance(external_docs, dict) and external_docs:
        decoded["externalDocs"] = external_docs
    if doc_info.get("version"):
        decoded["docVersion"] = str(doc_info["version"])
    if content_types:
        decoded["contentTypes"] = content_types
    return decoded


def positive_status(endpoint: dict[str, Any]) -> int:
    responses = endpoint["responses"]
    for code, definition in responses.items():
        if re.fullmatch(r'2\d\d', str(code)) and isinstance(definition, dict) and definition.get('x-success-schema'):
            return int(code)
    for code in responses:
        try:
            numeric = int(code)
        except (ValueError, TypeError):
            continue
        if 200 <= numeric < 300:
            return numeric
    return 200


def rejection_status(endpoint: dict[str, Any], fallback: int = 400) -> int:
    for code in endpoint["responses"]:
        try:
            numeric = int(code)
        except (ValueError, TypeError):
            continue
        if numeric in {400, 401, 403, 404, 422}:
            return numeric
    return fallback


def response_business_codes(responses: dict[str, Any], expected_status: int, *, positive=True) -> list[Any]:
    """Extract the documented top-level business codes for one HTTP response."""
    response = responses.get(str(expected_status)) if isinstance(responses, dict) else None
    if not isinstance(response, dict):
        return []

    codes: list[Any] = []

    def add(value: Any) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            return
        normalized = str(value).strip()
        if normalized and normalized not in {str(item) for item in codes}:
            codes.append(value)

    def add_response_value(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("code", "errCode", "errorCode"):
                if key in value:
                    add(value[key])

    def add_schema(schema: Any) -> None:
        if not isinstance(schema, dict):
            return
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key in ("code", "errCode", "errorCode"):
                field = properties.get(key)
                if not isinstance(field, dict):
                    continue
                if "const" in field:
                    add(field["const"])
                for value in field.get("enum") or []:
                    add(value)
        for key in ("oneOf", "anyOf", "allOf"):
            for branch in schema.get(key) or []:
                add_schema(branch)

    if positive and 200 <= expected_status < 300:
        add_schema(response.get('x-success-schema'))
        if codes:
            return codes
    for candidate in (response, response.get("x-success-schema")):
        add_response_value(candidate)
        add_schema(candidate)

    content = response.get("content")
    if isinstance(content, dict):
        for media in content.values():
            if not isinstance(media, dict):
                continue
            add_response_value(media.get("example"))
            examples = media.get("examples")
            if isinstance(examples, dict):
                for example in examples.values():
                    if isinstance(example, dict):
                        add_response_value(example.get("value"))
            add_schema(media.get("schema"))
    return codes


NO_SAMPLE = object()


def sample_value(schema: dict[str, Any], value=NO_SAMPLE) -> Any:
    if not isinstance(schema, dict):
        return value if value is not NO_SAMPLE else "test"
    if value is NO_SAMPLE:
        for key in ("example", "default", "const"):
            if key in schema:
                value = schema[key]
                break
    variants = [part for part in (schema.get("oneOf") or schema.get("anyOf") or [])
                if isinstance(part, dict) and part.get("type") != "null"]
    if variants:
        branch = next((part for part in variants if isinstance(value, dict) and
                       all(name in value for name in part.get("required", []))), variants[0])
        schema = {**schema, "allOf": [*(schema.get("allOf") or []), branch]}
    if value is NO_SAMPLE and schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    parts = schema.get("allOf") or []
    if parts:
        own_schema = {key: item for key, item in schema.items() if key not in {"allOf", "oneOf", "anyOf"}}
        for part in [*parts, own_schema]:
            if part:
                value = sample_value(part, value)
        return value if value is not NO_SAMPLE else "test-value"
    props = schema.get("properties") or {}
    if (kind == "object" or props or isinstance(value, dict)) and (value is NO_SAMPLE or isinstance(value, dict)):
        result = dict(value) if isinstance(value, dict) else {}
        for name, field in props.items():
            if isinstance(field, dict) and field.get("readOnly"):
                result.pop(name, None)
                continue
            result[name] = sample_value(field, result.get(name, NO_SAMPLE))
        return result
    if kind == "array":
        if isinstance(value, list):
            return [sample_value(schema.get("items", {}), item) for item in value]
        if value is NO_SAMPLE:
            return [sample_value(schema.get("items", {})) for _ in range(max(1, min(schema.get("minItems", 1), 10)))]
    if value is not NO_SAMPLE:
        return value
    if kind == "integer":
        return schema.get("minimum", 1)
    if kind == "number":
        return schema.get("minimum", 1.0)
    if kind == "boolean":
        return True
    return "test-value"


def resolved_params(endpoint: dict[str, Any]) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    path_values: dict[str, str] = {}
    query: dict[str, str] = {}
    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    for parameter in endpoint["params"]:
        name = parameter.get("name")
        if not name:
            continue
        schema = parameter.get("schema") or parameter
        value = sample_value(schema, parameter.get("example", NO_SAMPLE))
        if value is None:
            # Null defaults stay visible in the editor without becoming literal values on the wire.
            if parameter.get("in") != "cookie":
                target = {"path": path_values, "query": query, "header": headers}.get(parameter.get("in"))
                if target is not None:
                    target[name] = ""
            else:
                cookies[name] = ""
            continue
        if parameter.get("in") == "path":
            path_values[name] = str(value)
        elif parameter.get("in") == "query":
            query[name] = str(value)
        elif parameter.get("in") == "header":
            headers[name] = str(value)
        elif parameter.get("in") == "cookie":
            cookies[name] = str(value)
    if cookies:
        headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
    path = endpoint["path"]
    for name in re.findall(r"\{([^}]+)\}", path):
        path_values.setdefault(name, "1")
    return path_values, query, headers


def documented_error_scenarios(endpoint: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract structured non-2xx error scenarios from OpenAPI response tables, examples, and schemas."""
    responses = endpoint.get("responses")
    if not isinstance(responses, dict):
        return []

    scenarios: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, str, str]] = set()

    def _parse_code(raw: Any) -> int | str | None:
        if isinstance(raw, bool) or raw is None:
            return None
        if isinstance(raw, int):
            return raw
        text = str(raw).strip()
        if not text or text in {"-", "—", "null", "None", "N/A"}:
            return None
        if re.fullmatch(r"-?\d+", text):
            return int(text)
        return text

    def _condition_key(text: str) -> str:
        lowered = re.sub(r"\s+", "", (text or "").lower())
        lowered = re.sub(r"[，。；;、,:：()（）\[\]【】\"'`]+", "", lowered)
        return lowered[:36]

    def _add(status: int, code: Any, condition: str = "", message_example: str = "", data_hint: str = "") -> None:
        parsed_code = _parse_code(code)
        clean_condition = re.sub(r"\s+", " ", (condition or "").strip())
        clean_message = re.sub(r"\s+", " ", (message_example or "").strip())
        clean_data = re.sub(r"\s+", " ", (data_hint or "").strip())
        code_str = "" if parsed_code is None else str(parsed_code)
        cond_key = _condition_key(clean_condition or clean_message)
        if not cond_key and code_str:
            # Don't add a bare code-only entry if a richer scenario for the same (status, code) already exists.
            if any(item["status"] == status and str(item.get("code") or "") == code_str for item in scenarios):
                return
        key = (status, code_str, cond_key)
        if key in seen_keys:
            return
        seen_keys.add(key)
        scenarios.append({
            "status": status,
            "code": parsed_code,
            "condition": clean_condition,
            "messageExample": clean_message,
            "dataHint": clean_data,
        })

    def _parse_markdown_table(status: int, description: str) -> int:
        added = 0
        lines = [line.strip() for line in description.splitlines() if line.strip().startswith("|")]
        if len(lines) < 3:
            return 0
        header_cells = [cell.strip().lower() for cell in lines[0].strip("|").split("|")]
        if not any("code" in cell or "业务码" in cell or "错误码" in cell for cell in header_cells):
            return 0
        idx_http = next((i for i, c in enumerate(header_cells) if "http" in c or "状态" in c), None)
        idx_code = next((i for i, c in enumerate(header_cells) if "code" in c or "业务码" in c or "错误码" in c), None)
        idx_cond = next((i for i, c in enumerate(header_cells) if any(k in c for k in ("触发", "条件", "说明", "原因", "场景", "condition", "desc"))), None)
        idx_msg = next((i for i, c in enumerate(header_cells) if any(k in c for k in ("提示", "message", "msg", "示例"))), None)
        idx_data = next((i for i, c in enumerate(header_cells) if "data" in c or "数据" in c), None)
        for row_line in lines[2:]:
            cells = [cell.strip() for cell in row_line.strip("|").split("|")]
            if not cells or all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                continue
            row_status = status
            if idx_http is not None and idx_http < len(cells) and re.fullmatch(r"\d{3}", cells[idx_http]):
                row_status = int(cells[idx_http])
            code = cells[idx_code] if idx_code is not None and idx_code < len(cells) else None
            cond = cells[idx_cond] if idx_cond is not None and idx_cond < len(cells) else ""
            msg = cells[idx_msg] if idx_msg is not None and idx_msg < len(cells) else ""
            data_hint = cells[idx_data] if idx_data is not None and idx_data < len(cells) else ""
            _add(row_status, code, cond, msg, data_hint)
            added += 1
        return added

    def _collect_schema_codes(schema: Any) -> list[Any]:
        found: list[Any] = []
        if not isinstance(schema, dict):
            return found
        props = schema.get("properties")
        if isinstance(props, dict):
            for key in ("code", "errCode", "errorCode"):
                field = props.get(key)
                if isinstance(field, dict):
                    if "const" in field:
                        found.append(field["const"])
                    for val in field.get("enum") or []:
                        found.append(val)
        for branch_key in ("oneOf", "anyOf", "allOf"):
            for branch in schema.get(branch_key) or []:
                found.extend(_collect_schema_codes(branch))
        return found

    numeric_items: list[tuple[int, dict[str, Any]]] = []
    for raw_status, definition in responses.items():
        try:
            numeric = int(str(raw_status))
        except (TypeError, ValueError):
            continue
        if 400 <= numeric <= 599 and isinstance(definition, dict):
            numeric_items.append((numeric, definition))
    numeric_items.sort(key=lambda item: item[0])

    for status, definition in numeric_items:
        description = str(definition.get("description") or "").strip()
        table_count = _parse_markdown_table(status, description)
        content = definition.get("content")
        examples_count = 0
        if isinstance(content, dict):
            for media in content.values():
                if not isinstance(media, dict):
                    continue
                examples = media.get("examples")
                if isinstance(examples, dict):
                    for ex in examples.values():
                        if not isinstance(ex, dict):
                            continue
                        val = ex.get("value")
                        code = val.get("code") if isinstance(val, dict) else None
                        msg = str(val.get("message") or "") if isinstance(val, dict) else ""
                        data_val = val.get("data") if isinstance(val, dict) else None
                        data_hint = "errors" if isinstance(data_val, dict) and "errors" in data_val else ("null" if data_val is None else "")
                        summary = str(ex.get("summary") or "").strip()
                        if code is not None and summary:
                            summary = re.sub(rf"^{re.escape(str(code))}\s*[：:]\s*", "", summary)
                        if code is not None or summary or msg:
                            _add(status, code, summary or description, msg, data_hint)
                            examples_count += 1
                if table_count == 0 and examples_count == 0:
                    for code in _collect_schema_codes(media.get("schema")):
                        _add(status, code, description)
        if table_count == 0 and examples_count == 0:
            if not any(item["status"] == status for item in scenarios):
                codes = response_business_codes(responses, status, positive=False)
                if codes:
                    for code in codes:
                        _add(status, code, description)
                elif description:
                    _add(status, None, description)
    return scenarios


def case_for(endpoint: dict[str, Any], name: str, category: str, expected: int, *, body: Any = None,
             query: dict[str, str] | None = None, path_values: dict[str, str] | None = None,
             headers: dict[str, str] | None = None,
             auth_override: str | None = None, assertions: list[dict[str, Any]] | None = None,
             enabled: bool = True) -> dict[str, Any]:
    base_path_values, base_query, base_headers = resolved_params(endpoint)
    if path_values:
        base_path_values.update({str(k): str(v) for k, v in path_values.items() if v is not None})
    base_query.update(query or {})
    if headers:
        base_headers.update({str(k): str(v) for k, v in headers.items()})
    case = {
        "id": uuid.uuid4().hex[:12], "name": name, "category": category, "endpointId": endpoint["id"],
        "method": endpoint["method"], "path": endpoint["path"], "pathValues": base_path_values,
        "query": base_query, "headers": base_headers, "body": body, "expectedStatus": expected,
        "enabled": enabled, "authOverride": auth_override, "assertions": list(assertions or []),
    }
    if codes := response_business_codes(endpoint.get("responses") or {}, expected, positive=category == '正向场景'):
        case["expectedBusinessCodes"] = codes
    return case


def _code_assertions(code: Any, *, expect_errors: bool = False) -> list[dict[str, Any]]:
    assertions: list[dict[str, Any]] = []
    if code is not None and not isinstance(code, bool):
        assertions.append({"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": code})
    if expect_errors:
        assertions.append({"type": "jsonpath", "target": "$.data.errors", "operator": "exists", "expected": None})
    return assertions


def _wrong_type_value(field_schema: dict[str, Any]) -> Any:
    kind = field_schema.get("type")
    if kind == "string":
        return 12345
    if kind in {"integer", "number"}:
        return "invalid-number"
    if kind == "boolean":
        return "not-a-boolean"
    if kind == "array":
        return "not-an-array"
    if kind == "object":
        return "not-an-object"
    return 12345


def _account_field_name(body_schema: dict[str, Any], positive_body: Any) -> str | None:
    if not isinstance(positive_body, dict):
        return None
    for candidate in ("account", "username", "login", "phone", "mobile", "email"):
        if candidate in positive_body:
            return candidate
    props = body_schema.get("properties") if isinstance(body_schema, dict) else {}
    if isinstance(props, dict):
        for name in props:
            if any(k in name.lower() for k in ("account", "user", "phone", "email")):
                return name
    return None


def _password_field_name(body_schema: dict[str, Any], positive_body: Any) -> str | None:
    if not isinstance(positive_body, dict):
        return None
    for candidate in ("password", "passwd", "pwd"):
        if candidate in positive_body:
            return candidate
    props = body_schema.get("properties") if isinstance(body_schema, dict) else {}
    if isinstance(props, dict):
        for name in props:
            if "pass" in name.lower() or "pwd" in name.lower():
                return name
    return None


def build_cases(endpoint: dict[str, Any], categories: list[str]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    label = endpoint["summary"] or endpoint["path"]
    body_def = endpoint.get("body") or {}
    body_schema = body_def.get("schema", {}) if isinstance(body_def, dict) else {}
    positive_body = sample_value(body_schema) if body_schema else None
    scenarios = documented_error_scenarios(endpoint)

    validation_scenario = next(
        (
            item for item in scenarios
            if item["status"] in {400, 422}
            and (
                "errors" in (item.get("dataHint") or "").lower()
                or any(k in (item.get("condition") or "") for k in ("必填", "参数校验", "字段", "类型", "边界", "枚举"))
            )
        ),
        None,
    )
    val_status = validation_scenario["status"] if validation_scenario else rejection_status(endpoint)
    val_assertions = (
        _code_assertions(
            validation_scenario.get("code"),
            expect_errors="errors" in (validation_scenario.get("dataHint") or "").lower(),
        )
        if validation_scenario
        else []
    )

    if "正向场景" in categories:
        cases.append(case_for(endpoint, f"{label} - 正向请求", "正向场景", positive_status(endpoint), body=positive_body))

    if "参数校验" in categories:
        required_body = (body_schema.get("required") or []) if isinstance(body_schema, dict) else []
        props = (body_schema.get("properties") or {}) if isinstance(body_schema, dict) else {}
        if required_body and isinstance(positive_body, dict):
            for missing in required_body[:6]:
                invalid_body = {key: value for key, value in positive_body.items() if key != missing}
                cases.append(case_for(
                    endpoint, f"{label} - 缺少必填参数 {missing}", "参数校验",
                    val_status, body=invalid_body, assertions=val_assertions,
                ))
        if isinstance(positive_body, dict) and isinstance(props, dict):
            empty_count = 0
            for field_name, field_schema in props.items():
                if not isinstance(field_schema, dict):
                    continue
                if field_schema.get("type") == "string" and (field_schema.get("minLength") or 0) >= 1 and empty_count < 4:
                    empty_body = {**positive_body, field_name: ""}
                    cases.append(case_for(
                        endpoint, f"{label} - {field_name} 为空字符串", "参数校验",
                        val_status, body=empty_body, assertions=val_assertions,
                    ))
                    empty_count += 1
            type_count = 0
            for field_name in [*(required_body or []), *props.keys()]:
                if type_count >= 2:
                    break
                field_schema = props.get(field_name)
                if not isinstance(field_schema, dict) or not field_schema.get("type"):
                    continue
                if any(c["name"].endswith(f"{field_name} 类型错误") for c in cases):
                    continue
                wrong_body = {**positive_body, field_name: _wrong_type_value(field_schema)}
                cases.append(case_for(
                    endpoint, f"{label} - {field_name} 类型错误", "参数校验",
                    val_status, body=wrong_body, assertions=val_assertions,
                ))
                type_count += 1
        if body_def.get("required") and positive_body is not None:
            cases.append(case_for(
                endpoint, f"{label} - 请求体缺失", "参数校验",
                val_status, body=None, assertions=val_assertions,
            ))
        required_params = [item for item in endpoint["params"] if item.get("required") and item.get("in") == "query"]
        for required_param in required_params[:4]:
            invalid = case_for(
                endpoint, f"{label} - 缺少查询参数 {required_param['name']}", "参数校验",
                val_status, body=positive_body, assertions=val_assertions,
            )
            invalid["query"].pop(required_param["name"], None)
            cases.append(invalid)
        path_params = [item for item in endpoint["params"] if item.get("in") == "path" and item.get("name")]
        for path_param in path_params[:3]:
            pschema = path_param.get("schema") or path_param
            if isinstance(pschema, dict) and pschema.get("type") in {"integer", "number"}:
                cases.append(case_for(
                    endpoint, f"{label} - 路径参数 {path_param['name']} 非整数", "参数校验",
                    val_status, body=positive_body, path_values={path_param["name"]: "abc"},
                    assertions=val_assertions,
                ))
        if not required_body and not required_params and not path_params and endpoint["method"] in {"POST", "PUT", "PATCH"}:
            cases.append(case_for(
                endpoint, f"{label} - 空请求体", "参数校验",
                val_status, body={}, assertions=val_assertions,
            ))

    if "权限校验" in categories and endpoint["security"]:
        auth_status = next((int(code) for code in endpoint["responses"] if str(code) in {"401", "403"}), 401)
        auth_scenario = next((item for item in scenarios if item["status"] == auth_status), None)
        auth_assertions = _code_assertions(auth_scenario.get("code")) if auth_scenario else []
        cases.append(case_for(
            endpoint, f"{label} - 缺少认证信息", "权限校验", auth_status,
            body=positive_body, auth_override="none", assertions=auth_assertions,
        ))

    if "异常处理" in categories:
        exception_added = 0
        account_field = _account_field_name(body_schema, positive_body)
        password_field = _password_field_name(body_schema, positive_body)
        for scenario in scenarios:
            status = scenario["status"]
            code = scenario.get("code")
            cond = scenario.get("condition") or ""
            msg = scenario.get("messageExample") or ""
            combined = f"{cond} {msg}".lower()
            code_tag = f"（code={code}）" if code is not None else ""
            assertions = _code_assertions(code)

            # Skip the primary 400/422 field-validation row here because 参数校验 already expands it per field.
            if scenario is validation_scenario and "参数校验" in categories:
                continue

            if status in {400, 422} and (
                str(code) == "10002"
                or ("json" in combined and any(k in combined for k in ("语法", "非法", "格式", "syntax", "invalid")))
            ):
                cases.append(case_for(
                    endpoint, f"{label} - 非法 JSON 语法请求体{code_tag}", "异常处理", status,
                    headers={"Content-Type": "application/json"},
                    body='{"account": "bad_json",',
                    assertions=assertions,
                ))
                exception_added += 1
            elif status in {400, 422} and any(k in combined for k in ("multipart", "parsing the body", "解析请求体", "读取/解析")):
                cases.append(case_for(
                    endpoint, f"{label} - 损坏的 multipart 请求体解析失败{code_tag}", "异常处理", status,
                    headers={"Content-Type": "multipart/form-data; boundary=----broken-boundary"},
                    body='------broken-boundary\r\nContent-Disposition: form-data; name="file"',
                    assertions=assertions,
                ))
                exception_added += 1
            elif status == 401 and (account_field or password_field) and any(k in combined for k in ("账号", "密码", "用户名", "登录", "credential", "password")):
                if any(k in combined for k in ("不存在", "已删除", "not exist")) and account_field and isinstance(positive_body, dict):
                    cases.append(case_for(
                        endpoint, f"{label} - 账号不存在或已删除{code_tag}", "异常处理", status,
                        body={**positive_body, account_field: "nonexistent_user_404"},
                        assertions=assertions,
                    ))
                    exception_added += 1
                if any(k in combined for k in ("密码", "password")) and password_field and isinstance(positive_body, dict):
                    cases.append(case_for(
                        endpoint, f"{label} - 密码错误{code_tag}", "异常处理", status,
                        body={**positive_body, password_field: "Wrong#Pass_Invalid!"},
                        assertions=assertions,
                    ))
                    exception_added += 1
            elif status == 403 and any(k in combined for k in ("禁用", "status=0", "disabled")):
                disabled_body = {**positive_body, account_field: "${disabled_account}"} if (account_field and isinstance(positive_body, dict)) else positive_body
                cases.append(case_for(
                    endpoint, f"{label} - 账号已被禁用{code_tag}", "异常处理", status,
                    body=disabled_body, assertions=assertions,
                ))
                exception_added += 1
            elif status == 403 and any(k in combined for k in ("锁定", "locked", "locked_until")):
                locked_body = {**positive_body, account_field: "${locked_account}"} if (account_field and isinstance(positive_body, dict)) else positive_body
                cases.append(case_for(
                    endpoint, f"{label} - 账号已锁定{code_tag}", "异常处理", status,
                    body=locked_body, assertions=assertions,
                ))
                exception_added += 1
            elif status >= 500:
                cases.append(case_for(
                    endpoint, f"{label} - 服务器内部错误（需故障注入触发）{code_tag}", "异常处理", status,
                    body=positive_body, assertions=assertions, enabled=False,
                ))
                exception_added += 1
            elif status == 401 and endpoint["security"] and "权限校验" in categories:
                continue
            else:
                short_reason = (msg or cond or f"HTTP {status} 异常")[:40]
                not_found_path_values: dict[str, str] | None = None
                if status == 404:
                    path_params_404 = [item for item in endpoint["params"] if item.get("in") == "path" and item.get("name")]
                    if path_params_404:
                        not_found_path_values = {}
                        for pp in path_params_404:
                            pschema = pp.get("schema") or pp
                            not_found_path_values[pp["name"]] = (
                                "999999999" if isinstance(pschema, dict) and pschema.get("type") in {"integer", "number"} else "nonexistent-id-404"
                            )
                cases.append(case_for(
                    endpoint, f"{label} - {short_reason}{code_tag}", "异常处理", status,
                    body={"__invalid__": True} if body_schema and status in {400, 422} else positive_body,
                    path_values=not_found_path_values,
                    assertions=assertions,
                ))
                exception_added += 1

        if exception_added == 0:
            cases.append(case_for(
                endpoint, f"{label} - 非法请求参数", "异常处理",
                rejection_status(endpoint), body={"__invalid__": True} if body_schema else None,
            ))
    return cases


def sanitize(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "…"
    sensitive = re.compile(r"password|token|secret|authorization|api.?key|cookie|credential", re.I)
    if isinstance(value, dict):
        return {key: "[已脱敏]" if sensitive.search(str(key)) else sanitize(item, depth + 1) for key, item in list(value.items())[:80]}
    if isinstance(value, list):
        return [sanitize(item, depth + 1) for item in value[:30]]
    if isinstance(value, str) and len(value) > 1200:
        return value[:1200] + "…"
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class UrlImport(BaseModel):
    url: str
    syncEnvAuth: bool = True


class SwaggerPage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_inline_script = False
        self.spec_url: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_inline_script = not any(name == "src" for name, _ in attrs)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_inline_script = False

    def handle_data(self, data):
        if not self.in_inline_script or self.spec_url is not None:
            return
        options = re.search(r"\bSwaggerUIBundle\s*\(\s*\{(.*)", data, re.DOTALL)
        if options:
            match = re.search(
                r"""(?:^|[,\n])\s*(?:url|"url"|'url')\s*:\s*(["'])([^"'\r\n\\]+)\1""",
                options[1],
            )
            if match:
                self.spec_url = match[2]


def document_url(value: str) -> httpx.URL:
    url = httpx.URL(value)
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
        raise ValueError("请输入有效且不含账号密码的 HTTP/HTTPS 接口文档地址")
    return url


def url_origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


def read_online_document(
    client: rt.httpx.Client, url: httpx.URL, *, same_origin_as: httpx.URL | None = None,
) -> tuple[bytes, httpx.URL, str]:
    for _ in range(6):
        if same_origin_as is not None and url_origin(url) != url_origin(same_origin_as):
            raise ValueError("Swagger UI 的定义位于其他站点，请直接输入 OpenAPI JSON/YAML 地址")
        with client.stream("GET", url, follow_redirects=same_origin_as is None) as response:
            if same_origin_as is not None and response.next_request is not None:
                url = document_url(str(response.next_request.url))
                continue
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                if len(raw) + len(chunk) > MAX_SPEC_BYTES:
                    raise ValueError("接口文档超过 5 MB 限制")
                raw.extend(chunk)
            return bytes(raw), response.url, response.headers.get("content-type", "")
    raise ValueError("OpenAPI 定义地址重定向次数过多")


def is_html_document(raw: bytes, content_type: str) -> bool:
    prefix = raw.removeprefix(b"\xef\xbb\xbf").lstrip()
    media_type = content_type.split(";", 1)[0].strip().lower()
    return bool(re.match(rb"(?:<!doctype\s+html\b|<html\b)", prefix, re.I)) or (
        prefix.startswith(b"<") and media_type in {"text/html", "application/xhtml+xml"}
    )

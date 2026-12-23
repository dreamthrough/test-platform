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
    return resolved


def persist_endpoints(connection, spec_id: int, document: dict[str, Any], *, project_id: str | None = None) -> int:
    if project_id is None:
        spec_row = connection.execute("SELECT project_id FROM specs WHERE id=?", (spec_id,)).fetchone()
        project_id = spec_row["project_id"] if spec_row else "default"
    count = 0
    base_path = document.get("basePath", "") if document.get("swagger") else ""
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
                    body = {"required": body_params[0].get("required", False), "content": {"application/json": {"schema": body_params[0].get("schema", {})}}}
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
                body = {
                    **body,
                    "required": body.get("required", False),
                    "mediaType": body.get("mediaType") or media_type,
                    "schema": resolve_schema(media.get("schema", body.get("schema", {})), document),
                }
            params = []
            for parameter in merged_params.values():
                normalized = {**parameter}
                normalized["schema"] = imported_parameter_schema(normalized, document)
                params.append(normalized)
            responses = resolve_schema(operation.get("responses", {}), document)
            endpoint_id = f"{spec_id}:{method.upper()}:{path}"
            full_path = f"{base_path.rstrip('/')}{path}" if base_path else path
            raw_definition = {
                "basePath": base_path,
                "path": path,
                "method": method.upper(),
                "pathItem": original_path_item,
                "operation": original_operation,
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


def deduplicate_endpoints(connection, project_id: str | None = None) -> None:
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

    for duplicates in groups.values():
        if len(duplicates) < 2:
            continue
        keep = max(duplicates, key=lambda row: (row["spec_id"], row["id"]))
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
            for flow in connection.execute("SELECT id,endpoint_ids_json FROM flows").fetchall():
                endpoint_ids = json.loads(flow["endpoint_ids_json"])
                if old_id in endpoint_ids:
                    connection.execute("UPDATE flows SET endpoint_ids_json=? WHERE id=?", (json.dumps([keep["id"] if item == old_id else item for item in endpoint_ids]), flow["id"]))
            connection.execute("DELETE FROM endpoints WHERE id=?", (old_id,))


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
    return {
        "id": row["id"], "specId": row["spec_id"], "method": row["method"], "path": row["path"],
        "summary": row["summary"], "operationId": row["operation_id"], "tags": json.loads(row["tags_json"]),
        "security": security, "authSchemes": endpoint_auth_schemes(security, auth_schemes),
        "params": json.loads(row["params_json"]),
        "body": json.loads(row["body_json"]) if row["body_json"] else None,
        "responses": json.loads(row["responses_json"]),
    }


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


def case_for(endpoint: dict[str, Any], name: str, category: str, expected: int, *, body: Any = None,
             query: dict[str, str] | None = None, auth_override: str | None = None) -> dict[str, Any]:
    path_values, base_query, headers = resolved_params(endpoint)
    base_query.update(query or {})
    case = {
        "id": uuid.uuid4().hex[:12], "name": name, "category": category, "endpointId": endpoint["id"],
        "method": endpoint["method"], "path": endpoint["path"], "pathValues": path_values,
        "query": base_query, "headers": headers, "body": body, "expectedStatus": expected,
        "enabled": True, "authOverride": auth_override,
    }
    if codes := response_business_codes(endpoint.get("responses") or {}, expected, positive=category == '正向场景'):
        case["expectedBusinessCodes"] = codes
    return case


def build_cases(endpoint: dict[str, Any], categories: list[str]) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    body_schema = (endpoint.get("body") or {}).get("schema", {})
    positive_body = sample_value(body_schema) if body_schema else None
    if "正向场景" in categories:
        cases.append(case_for(endpoint, f"{endpoint['summary'] or endpoint['path']} - 正向请求", "正向场景", positive_status(endpoint), body=positive_body))
    if "参数校验" in categories:
        required_body = (body_schema.get("required") or []) if isinstance(body_schema, dict) else []
        if required_body and isinstance(positive_body, dict):
            missing = required_body[0]
            invalid_body = {key: value for key, value in positive_body.items() if key != missing}
            cases.append(case_for(endpoint, f"{endpoint['summary'] or endpoint['path']} - 缺少必填参数 {missing}", "参数校验", rejection_status(endpoint), body=invalid_body))
        required_param = next((item for item in endpoint["params"] if item.get("required") and item.get("in") == "query"), None)
        if required_param:
            invalid = case_for(endpoint, f"{endpoint['summary'] or endpoint['path']} - 缺少查询参数 {required_param['name']}", "参数校验", rejection_status(endpoint), body=positive_body)
            invalid["query"].pop(required_param["name"], None)
            cases.append(invalid)
        if not required_body and not required_param and endpoint["method"] in {"POST", "PUT", "PATCH"}:
            cases.append(case_for(endpoint, f"{endpoint['summary'] or endpoint['path']} - 空请求体", "参数校验", rejection_status(endpoint), body={}))
    if "权限校验" in categories and endpoint["security"]:
        auth_status = next((int(code) for code in endpoint["responses"] if str(code) in {"401", "403"}), 401)
        cases.append(case_for(endpoint, f"{endpoint['summary'] or endpoint['path']} - 缺少认证信息", "权限校验", auth_status, body=positive_body, auth_override="none"))
    if "异常处理" in categories:
        cases.append(case_for(endpoint, f"{endpoint['summary'] or endpoint['path']} - 非法请求参数", "异常处理", rejection_status(endpoint), body={"__invalid__": True} if body_schema else None))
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

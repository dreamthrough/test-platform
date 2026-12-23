import json

from backend.main import build_cases, parse_document, resolve_schema


def test_parse_openapi_resolves_request_schema_and_auth():
    document = {
        "openapi": "3.0.3",
        "info": {"title": "契约"},
        "components": {
            "schemas": {"Login": {"type": "object", "required": ["username", "password"], "properties": {
                "username": {"type": "string", "example": "qa"}, "password": {"type": "string"}}}},
        },
        "paths": {"/login": {"post": {
            "summary": "登录", "security": [{"bearerAuth": []}],
            "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Login"}}}},
            "responses": {"200": {"description": "ok"}, "401": {"description": "unauthorized"}},
        }}},
    }
    parsed = parse_document(json.dumps(document).encode())
    resolved = resolve_schema(parsed["paths"]["/login"]["post"]["requestBody"]["content"]["application/json"]["schema"], parsed)
    assert resolved["required"] == ["username", "password"]


def test_case_generation_covers_positive_validation_and_auth():
    endpoint = {
        "id": "1:POST:/login", "method": "POST", "path": "/login", "summary": "登录",
        "operationId": "login", "tags": ["账号"], "security": ["bearerAuth"],
        "params": [], "body": {"required": True, "schema": {
            "type": "object", "required": ["username", "password"],
            "properties": {"username": {"type": "string", "example": "qa"}, "password": {"type": "string", "example": "secret"}},
        }}, "responses": {"200": {}, "400": {}, "401": {}},
    }
    generated = build_cases(endpoint, ["正向场景", "参数校验", "权限校验", "异常处理"])
    categories = {item["category"] for item in generated}
    assert categories == {"正向场景", "参数校验", "权限校验", "异常处理"}
    permission_case = next(item for item in generated if item["category"] == "权限校验")
    assert permission_case["authOverride"] == "none"
    assert permission_case["expectedStatus"] == 401
    assert next(item for item in generated if item["category"] == "正向场景")["body"]["username"] == "qa"


def test_path_parameters_get_safe_example_values():
    endpoint = {"id": "1:GET:/orders/{order_id}", "method": "GET", "path": "/orders/{order_id}",
                "summary": "订单详情", "operationId": "getOrder", "tags": [], "security": [],
                "params": [{"name": "order_id", "in": "path", "required": True, "schema": {"type": "integer", "example": 17}}],
                "body": None, "responses": {"200": {}}}
    case = build_cases(endpoint, ["正向场景"])[0]
    assert case["pathValues"] == {"order_id": "17"}

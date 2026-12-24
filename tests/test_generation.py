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


def test_documented_error_scenarios_and_rule_generation_cover_all_status_codes():
    from backend.services.openapi import documented_error_scenarios

    endpoint = {
        "id": "3:POST:/api/auth/login",
        "method": "POST",
        "path": "/api/auth/login",
        "summary": "用户登录",
        "operationId": "login",
        "tags": ["认证"],
        "security": [],
        "params": [],
        "body": {
            "required": True,
            "schema": {
                "type": "object",
                "required": ["account", "password"],
                "properties": {
                    "account": {"type": "string", "minLength": 1},
                    "password": {"type": "string", "minLength": 1},
                },
            },
        },
        "responses": {
            "200": {"description": "成功（code=0）"},
            "400": {
                "description": (
                    "| HTTP | code | 触发条件 | 提示示例 | data |\n"
                    "|---|---|---|---|---|\n"
                    "| 400 | 10001 | 必填字段缺失、类型/边界/枚举不符或自定义字段/模型校验失败；字段路径与原因见 data.errors | 参数校验失败 | errors 字段错误映射 |\n"
                    "| 400 | 10002 | 请求体被作为 JSON 解析但语法非法 | 请求体格式错误 | null |\n"
                    "| 400 | 10001 | 框架读取/解析请求体失败（如损坏的 multipart）；message 为实际解析错误 | There was an error parsing the body | null |"
                )
            },
            "401": {
                "description": (
                    "| HTTP | code | 触发条件 | 提示示例 | data |\n"
                    "|---|---|---|---|---|\n"
                    "| 401 | 20003 | 账号不存在、已删除或密码错误 | 用户名或密码错误 | null |"
                )
            },
            "403": {
                "description": (
                    "| HTTP | code | 触发条件 | 提示示例 | data |\n"
                    "|---|---|---|---|---|\n"
                    "| 403 | 20005 | 用户 status=0 | 账号已被禁用 | null |\n"
                    "| 403 | 20004 | locked_until 晚于当前时间 | 账号已锁定，请15分钟后重试 | null |"
                )
            },
            "500": {
                "description": (
                    "| HTTP | code | 触发条件 | 提示示例 | data |\n"
                    "|---|---|---|---|---|\n"
                    "| 500 | 10051 | 未处理的应用异常，如数据库/文件系统错误；不会将底层异常细节作为响应返回 | 服务器内部错误 | null |"
                )
            },
        },
    }

    scenarios = documented_error_scenarios(endpoint)
    assert len(scenarios) == 7
    assert [(s["status"], s["code"]) for s in scenarios] == [
        (400, 10001),
        (400, 10002),
        (400, 10001),
        (401, 20003),
        (403, 20005),
        (403, 20004),
        (500, 10051),
    ]

    cases = build_cases(endpoint, ["正向场景", "参数校验", "权限校验", "异常处理"])

    def expected_codes_for(case):
        return [a["expected"] for a in case.get("assertions", []) if (a.get("target") or a.get("path")) == "$.code"]

    # Validation covers both required fields missing, empty string, type error, and missing body with code=10001 + data.errors
    val_cases = [c for c in cases if c["category"] == "参数校验"]
    assert any(c["body"] == {"password": "test-value"} and expected_codes_for(c) == [10001] for c in val_cases)
    assert any(c["body"] == {"account": "test-value"} and expected_codes_for(c) == [10001] for c in val_cases)
    assert any(c["body"] == {"account": "", "password": "test-value"} for c in val_cases)
    assert any(c["body"] == {"account": "test-value", "password": ""} for c in val_cases)
    assert any(c["body"] is None for c in val_cases)

    # Exception cases cover 400/10002 invalid JSON, 400/10001 broken multipart, 401/20003, 403/20005, 403/20004, 500/10051
    exc_cases = [c for c in cases if c["category"] == "异常处理"]
    assert any(c["expectedStatus"] == 400 and expected_codes_for(c) == [10002] and isinstance(c["body"], str) and c["headers"].get("Content-Type") == "application/json" for c in exc_cases)
    assert any(c["expectedStatus"] == 400 and expected_codes_for(c) == [10001] and "multipart/form-data" in c["headers"].get("Content-Type", "") for c in exc_cases)
    assert sum(1 for c in exc_cases if c["expectedStatus"] == 401 and expected_codes_for(c) == [20003]) == 2
    assert any(c["expectedStatus"] == 403 and expected_codes_for(c) == [20005] and c["body"]["account"] == "${disabled_account}" for c in exc_cases)
    assert any(c["expectedStatus"] == 403 and expected_codes_for(c) == [20004] and c["body"]["account"] == "${locked_account}" for c in exc_cases)
    server_err = next(c for c in exc_cases if c["expectedStatus"] == 500)
    assert expected_codes_for(server_err) == [10051]
    assert server_err["enabled"] is False

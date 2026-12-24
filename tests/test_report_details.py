from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from backend import main


@pytest.fixture()
def report_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "test-report-details-secret-key")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "report-details.sqlite3")
    main.init_db()
    with TestClient(main.app) as client:
        yield client


def test_run_report_captures_execution_context_and_redacted_http_exchange(report_client):
    token_value = "fixture-secret-bearer-token-xyz"
    password_value = "SuperSecret!99"

    class Handler(BaseHTTPRequestHandler):
        def handle_req(self):
            length = int(self.headers.get("Content-Length", 0))
            _ = self.rfile.read(length) if length else b""
            if self.path == "/api/auth/login":
                payload = json.dumps({"code": 0, "data": {"accessToken": token_value}}).encode("utf-8")
            else:
                payload = json.dumps({
                    "code": 0,
                    "message": "success",
                    "data": {"userId": 7, "username": "user01"},
                }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Trace-Id", "trace-abc-123")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = handle_req

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        spec_doc = {
            "openapi": "3.0.3",
            "info": {"title": "Report Context API", "version": "1.0.0"},
            "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
            "paths": {
                "/api/auth/login": {
                    "post": {
                        "summary": "登录",
                        "security": [],
                        "requestBody": {
                            "required": True,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["account", "password"],
                                        "properties": {
                                            "account": {"type": "string"},
                                            "password": {"type": "string"},
                                        },
                                    }
                                }
                            },
                        },
                        "responses": {"200": {"description": "OK"}},
                    }
                },
                "/api/user/profile": {
                    "get": {
                        "summary": "查看个人信息",
                        "security": [{"bearerAuth": []}],
                        "responses": {"200": {"description": "OK"}},
                    }
                },
            },
        }
        assert report_client.post(
            "/api/specs/import-file",
            files={"file": ("spec.json", json.dumps(spec_doc), "application/json")},
        ).status_code == 200
        endpoints = report_client.get("/api/endpoints").json()["items"]
        profile_ep = next(ep for ep in endpoints if ep["path"] == "/api/user/profile")
        assert report_client.post(
            "/api/cases/generate",
            json={"endpointIds": [profile_ep["id"]], "categories": ["正向场景"]},
        ).status_code == 200
        profile_case = next(c for c in report_client.get("/api/cases").json()["items"] if c["path"] == "/api/user/profile")

        assert report_client.put(
            "/api/environments/test",
            json={
                "name": "测试环境",
                "baseUrl": base_url,
                "authType": "bearer",
                "variables": [
                    {"name": "login_account", "value": "user01", "secret": False},
                    {"name": "login_password", "secret": True},
                    {"name": "tenant", "value": "shop-cn", "secret": False},
                ],
            },
        ).status_code == 200

        started = report_client.post(
            "/api/runs",
            json={
                "environmentId": "test",
                "caseIds": [profile_case["id"]],
                "secretVariables": {"login_password": password_value},
            },
        )
        assert started.status_code == 200, started.text
        run_id = started.json()["id"]

        report = report_client.get(f"/api/runs/{run_id}").json()
        assert report["status"] == "passed"

        ctx = report["executionContext"]
        assert ctx["isSnapshot"] is True
        assert ctx["baseUrl"] == base_url
        assert ctx["authType"] == "bearer"
        assert ctx["account"] == {
            "configured": True,
            "value": "user01",
            "masked": None,
            "source": "login_account",
            "secret": False,
        }
        assert ctx["password"]["configured"] is True
        assert ctx["password"]["source"] == "login_password"
        assert str(len(password_value)) in ctx["password"]["masked"]
        assert ctx["authSummary"]["autoLoginExecuted"] is True
        assert ctx["authSummary"]["autoLoginPath"] == "/api/auth/login"
        assert ctx["authSummary"]["tokenSource"] == "auto_login"

        result = report["results"][0]
        req = result["requestDetails"]
        assert req["method"] == "GET"
        assert req["url"] == f"{base_url}/api/user/profile"
        assert req["headers"]["Authorization"] == "Bearer [已脱敏]"
        assert "Bearer" in req["authMode"]
        assert result["responseHeaders"]["X-Trace-Id"] == "trace-abc-123"
        assert result["responseSize"] > 0

        # Ensure raw secrets NEVER appear anywhere in report JSON.
        raw_report = json.dumps(report, ensure_ascii=False)
        assert token_value not in raw_report
        assert password_value not in raw_report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_legacy_run_without_context_json_returns_fallback_context(report_client):
    assert report_client.put(
        "/api/environments/test",
        json={
            "name": "测试环境",
            "baseUrl": "https://shop.example.test",
            "authType": "bearer",
            "variables": [
                {"name": "account", "value": "user01", "secret": False},
                {"name": "password", "value": "LegacyPass#1", "secret": False},
            ],
        },
    ).status_code == 200

    legacy_id = "6ff334168187"
    with main.db() as conn:
        conn.execute(
            """INSERT INTO runs(id, project_id, status, case_total, pass_count, fail_count,
               environment_name, started_at, finished_at, results_json, name, kind, allure_status)
               VALUES(?, 'default', 'passed', 1, 1, 0, '测试环境', ?, ?, ?, '已登录查看个人信息', 'cases', 'unavailable')""",
            (
                legacy_id,
                main.now(),
                main.now(),
                json.dumps([{"id": "c1", "name": "查看信息", "method": "GET", "path": "/api/user/profile",
                             "expectedStatus": 200, "actualStatus": 200, "outcome": "passed",
                             "responsePreview": {"code": 0, "data": {"username": "user01"}}}]),
            ),
        )

    report = report_client.get(f"/api/runs/{legacy_id}").json()
    ctx = report["executionContext"]
    assert ctx["isSnapshot"] is False
    assert ctx["baseUrl"] == "https://shop.example.test"
    assert ctx["account"]["value"] == "user01"
    assert ctx["account"]["source"] == "account"
    assert ctx["password"]["configured"] is True
    assert ctx["password"]["source"] == "password"
    assert "LegacyPass#1" not in json.dumps(report, ensure_ascii=False)


def test_agent_report_analysis_pinpoints_failed_assertions_without_llm(report_client):
    run_id = "3ab1adc152d0"
    results = [{
        "id": "388adb7719f8",
        "name": "已登录新增1条收货地址成功（业务流程步骤3）",
        "method": "POST",
        "path": "/api/user/addresses",
        "expectedStatus": 201,
        "actualStatus": 201,
        "expectedBusinessCodes": [0],
        "actualBusinessCode": 0,
        "durationMs": 1884.5,
        "outcome": "failed",
        "responsePreview": {
            "code": 0,
            "message": "success",
            "data": {"id": 1348, "city": "深圳市", "phone": "13800138001", "password": "secret-should-redact"},
        },
        "requestDetails": {
            "method": "POST",
            "url": "https://shop.example.test/api/user/addresses",
            "body": {"city": "深圳市", "phone": "13800138001", "password": "req-secret-should-redact"},
            "query": {},
        },
        "assertionResults": [
            {"type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京", "actual": None, "passed": False, "message": "JSONPath($.city) 目标路径不存在"},
            {"type": "jsonpath", "target": "$.phone", "operator": "regex", "expected": "^1[3-9]\\d{9}$", "actual": None, "passed": False, "message": "JSONPath($.phone) 目标路径不存在"},
        ],
        "message": "JSONPath($.city) 目标路径不存在；JSONPath($.phone) 目标路径不存在",
    }]
    with main.db() as conn:
        conn.execute(
            """INSERT INTO runs(id, project_id, status, case_total, pass_count, fail_count,
               environment_name, started_at, finished_at, results_json, name, kind, allure_status)
               VALUES(?, 'default', 'failed', 1, 0, 1, '测试环境', ?, ?, ?, ?, 'cases', 'ready')""",
            (run_id, main.now(), main.now(), json.dumps(results, ensure_ascii=False), results[0]["name"]),
        )

    # Works immediately without external LLM configured and catches BOTH path error AND value mismatch
    resp = report_client.post(
        "/api/ai/chat",
        json={"goal": f"分析报告 {run_id} 的失败原因并给出修复建议"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["reportIds"] == [run_id]
    assert "$.city" in body["answer"]
    assert "$.data.city" in body["answer"]
    assert "深圳市" in body["answer"]
    assert "北京" in body["answer"]
    assert "$.data.phone" in body["answer"]

    # Also verify explicit report lookup exposes sanitized requestBody, responsePreview, and candidate assertion check
    with main.db() as conn:
        detail = main.ProjectData(main.db, main.run_summary_wire).reports(conn, run_id, 1, details=True)[0]
    item = detail["results"][0]
    assert item["requestBody"]["city"] == "深圳市"
    assert item["requestBody"]["password"] == "[已脱敏]"
    assert item["responsePreview"]["data"]["city"] == "深圳市"
    assert item["responsePreview"]["data"]["password"] == "[已脱敏]"
    by_target = {a["target"]: a for a in item["failedAssertions"]}
    assert by_target["$.city"]["candidatePath"] == "$.data.city"
    assert by_target["$.city"]["candidateActual"] == "深圳市"
    assert by_target["$.city"]["candidatePassed"] is False
    assert by_target["$.phone"]["candidatePath"] == "$.data.phone"
    assert by_target["$.phone"]["candidatePassed"] is True
    raw_detail = json.dumps(detail, ensure_ascii=False)
    assert "secret-should-redact" not in raw_detail
    assert "req-secret-should-redact" not in raw_detail


def test_ai_endpoint_selection_disambiguates_sample_vs_real_spec(report_client, monkeypatch):
    # Default project already has sample POST /api/auth/login; import a real spec with POST /api/auth/login too.
    real_spec = {
        "openapi": "3.0.3",
        "info": {"title": "Demo Mall API", "version": "1.0.0"},
        "paths": {
            "/api/auth/login": {
                "post": {
                    "summary": "用户登录",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["account", "password"],
                                    "properties": {"account": {"type": "string"}, "password": {"type": "string"}},
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "OK"}},
                }
            }
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("mall.json", json.dumps(real_spec), "application/json")},
    ).status_code == 200
    all_eps = report_client.get("/api/endpoints").json()["items"]
    real_login = next(e for e in all_eps if e["path"] == "/api/auth/login" and e["specId"] != 1)

    selection_catalog_sizes = []

    def fake_complete(config, prompt):
        data = json.loads(prompt)
        if data["stage"] == "selectEndpoints":
            selection_catalog_sizes.append(len(data["endpointCatalog"]))
            # First call sees both sample & real login -> simulates model returning [] due to ambiguity.
            if len(selection_catalog_sizes) == 1:
                return json.dumps({"endpointIds": []})
            # Retry call only has real imported endpoints -> picks real login unambiguously.
            return json.dumps({"endpointIds": [real_login["id"]]})
        assert [e["id"] for e in data["endpoints"]] == [real_login["id"]]
        return json.dumps({
            "items": [
                {"endpointId": real_login["id"], "name": "用户正常登录成功", "category": "正向场景", "query": {}, "body": {"account": "user01", "password": "pw"}, "expectedStatus": 200}
            ]
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    resp = report_client.post(
        "/api/cases/generate",
        json={
            "endpointIds": [],
            "categories": ["正向场景"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "extraConditions": "生成用户登录相关的测试用例",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"count": 1, "mode": "ai", "endpointCount": 1}
    assert selection_catalog_sizes == [len(all_eps), 1]

    # Also verify streaming NDJSON endpoint emits real-time progress stages and deduplicates already-created case.
    selection_catalog_sizes.clear()
    stream_resp = report_client.post(
        "/api/cases/generate/stream",
        json={
            "endpointIds": [],
            "categories": ["正向场景"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "extraConditions": "生成用户登录相关的测试用例",
        },
    )
    assert stream_resp.status_code == 200, stream_resp.text
    events = [json.loads(line) for line in stream_resp.text.splitlines() if line.strip()]
    stages = [e.get("stage") for e in events if e.get("type") == "progress"]
    assert "validate" in stages
    assert "select_endpoints" in stages
    assert "select_endpoints_retry" in stages
    assert "generate_cases" in stages
    assert "dedup" in stages
    assert "saving" in stages
    assert events[-1]["type"] == "done"
    assert events[-1]["result"] == {"count": 0, "mode": "ai", "endpointCount": 0, "skippedDuplicates": 1}


def test_case_generation_deduplicates_and_persists_error_code_assertions(report_client, monkeypatch):
    real_spec = {
        "openapi": "3.0.3",
        "info": {"title": "Demo Mall API", "version": "1.0.0"},
        "paths": {
            "/api/auth/login": {
                "post": {
                    "summary": "用户登录",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["account", "password"],
                                    "properties": {
                                        "account": {"type": "string", "minLength": 1},
                                        "password": {"type": "string", "minLength": 1},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {"description": "成功"},
                        "400": {
                            "description": (
                                "| HTTP | code | 触发条件 | 提示示例 | data |\n"
                                "|---|---|---|---|---|\n"
                                "| 400 | 10001 | 必填字段缺失、类型/边界/枚举不符 | 参数校验失败 | errors 字段错误映射 |\n"
                                "| 400 | 10002 | 请求体被作为 JSON 解析但语法非法 | 请求体格式错误 | null |"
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
                    },
                }
            }
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("mall-auth.json", json.dumps(real_spec), "application/json")},
    ).status_code == 200
    all_eps = report_client.get("/api/endpoints").json()["items"]
    login_ep = next(e for e in all_eps if e["path"] == "/api/auth/login" and e["specId"] != 1)

    # Seed an existing empty-account case (like 1e8f1c3e6c24) and wrong-password case (like ff1510a1732a)
    with main.db() as conn:
        conn.execute(
            """INSERT INTO cases(id,project_id,name,category,endpoint_id,method,path,query_json,path_values_json,headers_json,body_json,expected_status,enabled,auth_override,updated_at,assertions_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("existing_empty", "default", "登录时账号为空字符串", "参数校验", login_ep["id"], "POST", "/api/auth/login",
             "{}", "{}", "{}", json.dumps({"account": "", "password": "TestPass_123!"}), 400, 1, None, main.now(), "[]"),
        )
        conn.execute(
            """INSERT INTO cases(id,project_id,name,category,endpoint_id,method,path,query_json,path_values_json,headers_json,body_json,expected_status,enabled,auth_override,updated_at,assertions_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("existing_wrong_pw", "default", "使用错误密码登录失败", "异常处理", login_ep["id"], "POST", "/api/auth/login",
             "{}", "{}", "{}", json.dumps({"account": "test_user_01", "password": "WrongPass_123!"}), 401, 1, None, main.now(), "[]"),
        )

    captured_prompts = []

    def fake_complete(config, prompt):
        data = json.loads(prompt)
        captured_prompts.append(data)
        if data["stage"] == "selectEndpoints":
            return json.dumps({"endpointIds": [login_ep["id"]]})
        # Verify LLM receives existingCases and documentedErrorScenarios
        assert len(data["existingCases"]) == 2
        assert len(data["endpoints"][0]["documentedErrorScenarios"]) == 5
        # Return 2 duplicates (different wording + synthetic values) + 4 genuinely distinct error cases
        return json.dumps({
            "items": [
                # Duplicate of existing_empty (same as 3f05ccd45173 vs 1e8f1c3e6c24)
                {"endpointId": login_ep["id"], "name": "account 为空字符串时登录失败", "category": "参数校验",
                 "body": {"account": "", "password": "Synthetic#Pass2026"}, "expectedStatus": 400, "expectedBusinessCode": 10001},
                # Duplicate of existing_wrong_pw
                {"endpointId": login_ep["id"], "name": "账号正确但密码错误时登录失败", "category": "异常处理",
                 "body": {"account": "login_case_user_01", "password": "Wrong#Pass2026"}, "expectedStatus": 401, "expectedBusinessCode": 20003},
                # Distinct 401 nonexistent account
                {"endpointId": login_ep["id"], "name": "账号不存在时登录失败", "category": "异常处理",
                 "body": {"account": "nonexistent_user_01", "password": "Synthetic#Pass2026"}, "expectedStatus": 401, "expectedBusinessCode": 20003},
                # Distinct 400/10002 malformed JSON
                {"endpointId": login_ep["id"], "name": "请求体 JSON 语法非法", "category": "异常处理",
                 "headers": {"Content-Type": "application/json"}, "body": '{"account": "bad",', "expectedStatus": 400, "expectedBusinessCode": 10002},
                # Distinct 403/20005 disabled
                {"endpointId": login_ep["id"], "name": "账号已被禁用登录失败", "category": "异常处理",
                 "body": {"account": "${disabled_account}", "password": "Synthetic#Pass2026"}, "expectedStatus": 403, "expectedBusinessCode": 20005},
                # Distinct 403/20004 locked
                {"endpointId": login_ep["id"], "name": "账号已锁定登录失败", "category": "异常处理",
                 "body": {"account": "${locked_account}", "password": "Synthetic#Pass2026"}, "expectedStatus": 403, "expectedBusinessCode": 20004},
            ]
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    resp = report_client.post(
        "/api/cases/generate",
        json={
            "endpointIds": [],
            "categories": ["正向场景", "参数校验", "权限校验", "异常处理"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "extraConditions": "补齐登录失败用例",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"count": 4, "mode": "ai", "endpointCount": 1, "skippedDuplicates": 2}

    cases = report_client.get("/api/cases").json()["items"]
    by_name = {c["name"]: c for c in cases}
    assert "account 为空字符串时登录失败" not in by_name
    assert "账号正确但密码错误时登录失败" not in by_name
    assert by_name["账号已被禁用登录失败"]["assertions"] == [{"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 20005}]
    assert by_name["账号已锁定登录失败"]["assertions"] == [{"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 20004}]
    assert by_name["请求体 JSON 语法非法"]["body"] == '{"account": "bad",'
    assert by_name["请求体 JSON 语法非法"]["headers"]["Content-Type"] == "application/json"

    # Also verify: if AI omits a documented error code (e.g. 500/10051 or 400/10001 multipart), backend supplements it automatically.
    with main.db() as conn:
        conn.execute("DELETE FROM cases WHERE endpoint_id=?", (login_ep["id"],))

    def sparse_complete(config, prompt):
        data = json.loads(prompt)
        if data["stage"] == "selectEndpoints":
            return json.dumps({"endpointIds": [login_ep["id"]]})
        return json.dumps({
            "items": [
                {"endpointId": login_ep["id"], "name": "正常登录成功", "category": "正向场景",
                 "body": {"account": "user01", "password": "pw"}, "expectedStatus": 200},
            ]
        })

    monkeypatch.setattr(main, "complete", sparse_complete)
    resp2 = report_client.post(
        "/api/cases/generate",
        json={
            "endpointIds": [login_ep["id"]],
            "categories": ["正向场景", "异常处理"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "replaceExisting": True,
        },
    )
    assert resp2.status_code == 200, resp2.text
    after = [c for c in report_client.get("/api/cases").json()["items"] if c["endpointId"] == login_ep["id"]]
    covered_codes = {
        a["expected"]
        for c in after
        for a in (c.get("assertions") or [])
        if (a.get("target") or a.get("path")) == "$.code"
    }
    assert {10002, 20003, 20005, 20004} <= covered_codes


def test_project_memory_rest_api_secret_guard_and_generation_injection(report_client, monkeypatch):
    # 1. Secret values remain blocked while safe test rules mentioning "密码" or "${var}" are allowed
    blocked = report_client.post("/api/ai/memories", json={"content": "登录密码是 SuperSecret!123"})
    assert blocked.status_code == 400 and "可能包含凭据" in blocked.json()["detail"]

    blocked_jwt = report_client.post("/api/ai/memories", json={"content": "Bearer eyJhbGciOiJIUzI1NiJ9.payload12345"})
    assert blocked_jwt.status_code == 400 and "可能包含凭据" in blocked_jwt.json()["detail"]

    rule1 = "响应结构约定：业务字段位于 $.data.* 下，编写 JSONPath 断言应使用 $.data.<字段名>。"
    rule2 = "登录密码错误或账号不存在返回 HTTP 401 且 $.code=20003，账号禁用使用 ${disabled_account}。"
    r1 = report_client.post("/api/ai/memories", json={"content": rule1})
    assert r1.status_code == 200, r1.text
    assert r1.json()["item"]["text"] == rule1

    r2 = report_client.post("/api/ai/memories", json={"content": rule2})
    assert r2.status_code == 200, r2.text
    assert r2.json()["item"]["text"] == rule2

    listed = report_client.get("/api/ai/memories")
    assert listed.status_code == 200
    texts = [item["text"] for item in listed.json()["items"]]
    assert rule1 in texts and rule2 in texts

    # 2. Verify saved project memories are injected into AI case generation prompt
    ep = report_client.get("/api/endpoints").json()["items"][0]
    seen_memories = []

    def fake_complete(config, prompt):
        data = json.loads(prompt)
        seen_memories.extend(data.get("projectMemories") or [])
        return json.dumps({
            "items": [
                {"endpointId": ep["id"], "name": "带记忆约束的正向用例", "category": "正向场景", "expectedStatus": 200}
            ]
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    gen = report_client.post(
        "/api/cases/generate",
        json={
            "endpointIds": [ep["id"]],
            "categories": ["正向场景"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
        },
    )
    assert gen.status_code == 200, gen.text
    assert rule1 in seen_memories and rule2 in seen_memories

    # 3. Verify delete removes the memory cleanly
    mem_id = r1.json()["item"]["id"]
    deleted = report_client.delete(f"/api/ai/memories/{mem_id}")
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    remaining_texts = [item["text"] for item in report_client.get("/api/ai/memories").json()["items"]]
    assert rule1 not in remaining_texts and rule2 in remaining_texts


def test_spec_import_preview_completeness_and_deduplication(report_client):
    spec_v1 = {
        "openapi": "3.0.3",
        "info": {"title": "Order Center API", "version": "1.2.0", "description": "订单中心接口"},
        "servers": [{"url": "https://orders.example.test", "description": "生产"}],
        "paths": {
            "/api/v2/orders/{orderId}": {
                "post": {
                    "summary": "更新订单备注",
                    "description": "仅允许未发货订单更新备注，幂等键通过 Header 传入。",
                    "deprecated": True,
                    "operationId": "updateOrderRemark",
                    "tags": ["订单"],
                    "externalDocs": {"url": "https://docs.example.test/orders", "description": "文档"},
                    "parameters": [
                        {
                            "name": "orderId",
                            "in": "path",
                            "required": True,
                            "description": "订单编号",
                            "examples": {"sample": {"value": "ORD-2026-001"}},
                            "schema": {"type": "string"},
                        }
                    ],
                    "requestBody": {
                        "required": True,
                        "description": "备注更新载荷",
                        "content": {
                            "application/json": {
                                "example": {"remark": "工作日配送"},
                                "schema": {
                                    "type": "object",
                                    "required": ["remark"],
                                    "properties": {"remark": {"type": "string", "maxLength": 200}},
                                },
                            }
                        },
                    },
                    "responses": {"200": {"description": "更新成功"}},
                }
            }
        },
    }

    # 1. Preview returns project name & counts WITHOUT writing to DB
    preview1 = report_client.post(
        "/api/specs/preview-file",
        files={"file": ("orders-v1.json", json.dumps(spec_v1), "application/json")},
    )
    assert preview1.status_code == 200, preview1.text
    p1 = preview1.json()
    assert p1["projectId"] == "default"
    assert p1["projectName"]
    assert p1["title"] == "Order Center API"
    assert p1["version"] == "1.2.0"
    assert p1["endpointCount"] == 1
    assert p1["newCount"] == 1
    assert p1["identicalSpecExists"] is False
    assert not any(e["path"] == "/api/v2/orders/{orderId}" for e in report_client.get("/api/endpoints").json()["items"])

    # 2. Import records complete endpoint metadata (description, deprecated, servers, examples, contentTypes)
    imp1 = report_client.post(
        "/api/specs/import-file",
        files={"file": ("orders-v1.json", json.dumps(spec_v1), "application/json")},
    )
    assert imp1.status_code == 200, imp1.text
    assert not imp1.json().get("deduplicated")
    ep = next(e for e in report_client.get("/api/endpoints").json()["items"] if e["path"] == "/api/v2/orders/{orderId}")
    assert "幂等键" in ep["description"]
    assert ep["deprecated"] is True
    assert ep["docVersion"] == "1.2.0"
    assert ep["contentTypes"] == ["application/json"]
    assert ep["servers"][0]["url"] == "https://orders.example.test"
    assert ep["externalDocs"]["url"] == "https://docs.example.test/orders"
    assert ep["params"][0]["schema"]["example"] == "ORD-2026-001"
    assert ep["body"]["example"] == {"remark": "工作日配送"}

    # Generate a case linked to this endpoint so we verify reference migration on v2 update
    assert report_client.post(
        "/api/cases/generate",
        json={"endpointIds": [ep["id"]], "categories": ["正向场景"]},
    ).status_code == 200

    # 3. Preview & re-import exact same spec under a DIFFERENT filename -> deduplicated, no extra spec/endpoint row
    preview_dup = report_client.post(
        "/api/specs/preview-file",
        files={"file": ("orders-copy.json", json.dumps(spec_v1), "application/json")},
    )
    assert preview_dup.status_code == 200
    assert preview_dup.json()["identicalSpecExists"] is True
    assert preview_dup.json()["identicalCount"] == 1

    imp_dup = report_client.post(
        "/api/specs/import-file",
        files={"file": ("orders-copy.json", json.dumps(spec_v1), "application/json")},
    )
    assert imp_dup.status_code == 200
    assert imp_dup.json()["deduplicated"] is True
    order_specs = [s for s in report_client.get("/api/specs").json()["items"] if s["title"] == "Order Center API"]
    assert len(order_specs) == 1

    # 4. Import updated v2 of SAME title -> supersedes old endpoint row and migrates existing case reference
    spec_v2 = json.loads(json.dumps(spec_v1))
    spec_v2["info"]["version"] = "1.3.0"
    spec_v2["paths"]["/api/v2/orders/{orderId}"]["post"]["summary"] = "更新订单备注（支持加急）"
    spec_v2["paths"]["/api/v2/orders/{orderId}"]["post"]["deprecated"] = False

    preview2 = report_client.post(
        "/api/specs/preview-file",
        files={"file": ("orders-v2.json", json.dumps(spec_v2), "application/json")},
    )
    assert preview2.status_code == 200
    assert preview2.json()["sameTitleSpecExists"] is True
    assert preview2.json()["updatedCount"] == 1

    imp2 = report_client.post(
        "/api/specs/import-file",
        files={"file": ("orders-v2.json", json.dumps(spec_v2), "application/json")},
    )
    assert imp2.status_code == 200
    matching_eps = [e for e in report_client.get("/api/endpoints").json()["items"] if e["path"] == "/api/v2/orders/{orderId}"]
    assert len(matching_eps) == 1
    assert matching_eps[0]["summary"] == "更新订单备注（支持加急）"
    assert matching_eps[0]["deprecated"] is False
    # Existing case should have been migrated to the new endpoint ID
    linked_cases = [c for c in report_client.get("/api/cases").json()["items"] if c["path"] == "/api/v2/orders/{orderId}"]
    assert linked_cases and all(c["endpointId"] == matching_eps[0]["id"] for c in linked_cases)


def test_dependency_graph_auto_wire_build_flow_and_flow_management(report_client):
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Shop Flow API", "version": "1.0.0"},
        "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
        "paths": {
            "/api/auth/login": {
                "post": {
                    "tags": ["认证"], "summary": "用户登录", "security": [],
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["account", "password"],
                        "properties": {"account": {"type": "string"}, "password": {"type": "string"}},
                    }}}},
                    "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer"}, "data": {"type": "object", "properties": {"accessToken": {"type": "string"}}}},
                    }}}}},
                }
            },
            "/api/user/addresses": {
                "post": {
                    "tags": ["地址"], "summary": "新增收货地址", "security": [{"bearerAuth": []}],
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["city"], "properties": {"city": {"type": "string", "example": "北京"}},
                    }}}},
                    "responses": {"201": {"description": "Created", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer"}, "data": {"type": "object", "properties": {"id": {"type": "integer"}}}},
                    }}}}},
                },
                "get": {
                    "tags": ["地址"], "summary": "查询收货地址列表", "security": [{"bearerAuth": []}],
                    "responses": {"200": {"description": "OK"}},
                },
            },
            "/api/user/addresses/{id}": {
                "delete": {
                    "tags": ["地址"], "summary": "删除收货地址", "security": [{"bearerAuth": []}],
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("shop-flow.json", json.dumps(spec), "application/json")},
    ).status_code == 200

    graph_resp = report_client.get("/api/dependencies/graph")
    assert graph_resp.status_code == 200, graph_resp.text
    graph = graph_resp.json()
    assert graph["stats"]["dataEdgeCount"] >= 1
    assert graph["stats"]["authEdgeCount"] >= 3
    delete_node = next(n for n in graph["nodes"] if n["method"] == "DELETE" and n["path"] == "/api/user/addresses/{id}")
    post_node = next(n for n in graph["nodes"] if n["method"] == "POST" and n["path"] == "/api/user/addresses")
    assert any(e["from"] == post_node["id"] and e["to"] == delete_node["id"] and e["kind"] == "data" for e in graph["edges"])

    # Build flow automatically backtracking prerequisites from DELETE /api/user/addresses/{id}
    draft_resp = report_client.post(
        "/api/dependencies/build-flow",
        json={"targetEndpointId": delete_node["id"], "includePrerequisites": True},
    )
    assert draft_resp.status_code == 200, draft_resp.text
    draft = draft_resp.json()
    assert [s["path"] for s in draft["steps"]] == ["/api/auth/login", "/api/user/addresses", "/api/user/addresses/{id}"]
    assert draft["steps"][0]["body"] == {"account": "${login_account}", "password": "${login_password}"}
    assert draft["steps"][1]["captures"][0]["pointer"] == "/data/id"
    captured_var = draft["steps"][1]["captures"][0]["name"]
    assert draft["steps"][2]["pathValues"]["id"] == f"${{flow.{captured_var}}}"

    # Save flow with step-level assertions, duplicate it, verify risk diagnostics on broken pointer, then delete
    draft["steps"][1]["assertions"] = [{"type": "jsonpath", "target": "$.data.id", "operator": "exists", "expected": None}]
    saved = report_client.post(
        "/api/flows",
        json={"name": "地址创建并删除", "endpointIds": draft["endpointIds"], "steps": draft["steps"]},
    )
    assert saved.status_code == 200, saved.text
    flow_id = saved.json()["id"]

    flows = report_client.get("/api/flows").json()["items"]
    created = next(f for f in flows if f["id"] == flow_id)
    assert len(created["steps"][1]["assertions"]) == 1

    # Inject a wrong pointer (/id instead of /data/id) and missing variable to verify flow risk diagnostics
    bad_steps = json.loads(json.dumps(draft["steps"]))
    bad_steps[1]["captures"] = [{"name": "addrId", "pointer": "/id", "secret": False}]
    bad_steps[2]["pathValues"]["id"] = "${flow.missingVar}"
    assert report_client.put(
        f"/api/flows/{flow_id}",
        json={"name": "地址创建并删除", "endpointIds": draft["endpointIds"], "steps": bad_steps},
    ).status_code == 200
    graph_after = report_client.get("/api/dependencies/graph").json()
    risks = graph_after["flowAnalysis"][flow_id]["risks"]
    assert any(r["kind"] == "invalid_capture_pointer" and r.get("suggestedPointer") == "/data/id" for r in risks)
    assert any(r["kind"] == "missing_variable" and "missingVar" in r["message"] for r in risks)

    # Duplicate & delete flow
    dup = report_client.post(f"/api/flows/{flow_id}/duplicate")
    assert dup.status_code == 200 and dup.json()["name"].endswith("(副本)")
    dup_id = dup.json()["id"]
    assert report_client.delete(f"/api/flows/{dup_id}").status_code == 200
    assert not any(f["id"] == dup_id for f in report_client.get("/api/flows").json()["items"])


def test_spec_rules_sync_from_memories_and_enforce_during_generation(report_client, monkeypatch):
    # 1. Save a custom memory and sync it into project spec rules (idempotent)
    note = "地址断言规范：新增收货地址成功后必须校验 $.data.city 与 $.data.phone。"
    assert report_client.post("/api/ai/memories", json={"content": note}).status_code == 200

    synced1 = report_client.post("/api/spec-rules/sync-memories")
    assert synced1.status_code == 200, synced1.text
    assert synced1.json()["addedCount"] == 1
    assert any(r[0] == "地址断言规范" for r in synced1.json()["rules"])

    synced2 = report_client.post("/api/spec-rules/sync-memories")
    assert synced2.status_code == 200
    assert synced2.json()["addedCount"] == 0

    # 2. Import an endpoint with {code, data: {city, phone}} response wrapper
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Address API", "version": "1.0"},
        "paths": {
            "/api/user/addresses": {
                "post": {
                    "tags": ["地址"],
                    "summary": "新增收货地址",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["city"], "properties": {"city": {"type": "string", "example": "北京"}},
                    }}}},
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "code": {"type": "integer", "const": 0},
                                            "data": {"type": "object", "properties": {"city": {"type": "string"}, "phone": {"type": "string"}}},
                                        },
                                    }
                                }
                            },
                        }
                    },
                }
            }
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("addr.json", json.dumps(spec), "application/json")},
    ).status_code == 200
    addr_ep = next(e for e in report_client.get("/api/endpoints").json()["items"] if e["path"] == "/api/user/addresses")

    # 3. Rule-based generation applies custom [模块] prefix & required $.code == 0 assertion
    gen_rules = report_client.post(
        "/api/cases/generate",
        json={"endpointIds": [addr_ep["id"]], "categories": ["正向场景"], "replaceExisting": True},
    )
    assert gen_rules.status_code == 200, gen_rules.text
    rule_case = next(c for c in report_client.get("/api/cases").json()["items"] if c["endpointId"] == addr_ep["id"])
    assert rule_case["name"].startswith("[地址] ")
    assert any((a.get("target") or a.get("path")) == "$.code" and a.get("expected") == 0 for a in rule_case["assertions"])

    # 4. AI generation receives projectSpecRules AND auto-corrects root $.city -> $.data.city per spec rules
    seen_spec_rules = []

    def fake_complete(config, prompt):
        data = json.loads(prompt)
        seen_spec_rules.extend(data.get("projectSpecRules") or [])
        return json.dumps({
            "items": [{
                "endpointId": addr_ep["id"],
                "name": "[地址] 新增收货地址_正常_返回201",
                "category": "正向场景",
                "body": {"city": "北京"},
                "expectedStatus": 201,
                "assertions": [
                    {"type": "jsonpath", "path": "$.city", "operator": "eq", "expected": "北京"},
                ],
            }]
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    gen_ai = report_client.post(
        "/api/cases/generate",
        json={
            "endpointIds": [addr_ep["id"]],
            "categories": ["正向场景"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "replaceExisting": True,
        },
    )
    assert gen_ai.status_code == 200, gen_ai.text
    assert any("地址断言规范" in line for line in seen_spec_rules)
    ai_case = next(c for c in report_client.get("/api/cases").json()["items"] if c["endpointId"] == addr_ep["id"])
    paths = [a.get("target") for a in ai_case["assertions"]]
    assert "$.data.city" in paths and "$.city" not in paths
    assert "$.code" in paths


def test_ai_flow_generate_stream_prepends_login_fixes_pointers_and_adds_assertions(report_client, monkeypatch):
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Flow Stream API", "version": "1.0"},
        "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
        "paths": {
            "/api/auth/login": {
                "post": {
                    "tags": ["认证"], "summary": "用户登录", "security": [],
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["account", "password"],
                        "properties": {"account": {"type": "string"}, "password": {"type": "string"}},
                    }}}},
                    "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer", "const": 0}, "data": {"type": "object", "properties": {"accessToken": {"type": "string"}}}},
                    }}}}},
                }
            },
            "/api/user/addresses": {
                "post": {
                    "tags": ["地址"], "summary": "新增收货地址", "security": [{"bearerAuth": []}],
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["city"], "properties": {"city": {"type": "string", "example": "北京"}},
                    }}}},
                    "responses": {"201": {"description": "Created", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer", "const": 0}, "data": {"type": "object", "properties": {"id": {"type": "integer"}}}},
                    }}}}},
                }
            },
            "/api/user/addresses/{id}": {
                "delete": {
                    "tags": ["地址"], "summary": "删除收货地址", "security": [{"bearerAuth": []}],
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer", "const": 0}},
                    }}}}},
                }
            },
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("flow-stream.json", json.dumps(spec), "application/json")},
    ).status_code == 200
    all_eps = report_client.get("/api/endpoints").json()["items"]
    login_ep = next(e for e in all_eps if e["path"] == "/api/auth/login" and e["specId"] != 1)
    post_addr = next(e for e in all_eps if e["method"] == "POST" and e["path"] == "/api/user/addresses")
    del_addr = next(e for e in all_eps if e["method"] == "DELETE" and e["path"] == "/api/user/addresses/{id}")

    def fake_complete(config, prompt):
        data = json.loads(prompt)
        if data["stage"] == "selectEndpoints":
            # Simulate user/LLM omitting login endpoint
            return json.dumps({"endpointIds": [post_addr["id"], del_addr["id"]], "executionMode": "flow"})
        # Simulate LLM returning wrong capture pointer (/id instead of /data/id) on step 2
        assert [e["id"] for e in data["endpoints"]] == [login_ep["id"], post_addr["id"], del_addr["id"]]
        return json.dumps({
            "name": "收货地址新增与删除闭环",
            "steps": [
                {"endpointId": login_ep["id"], "name": "登录", "body": {"account": "${login_account}", "password": "${login_password}"}, "captures": []},
                {"endpointId": post_addr["id"], "name": "新增地址", "body": {"city": "北京"}, "captures": [{"name": "addrId", "pointer": "/id", "secret": False}]},
                {"endpointId": del_addr["id"], "name": "删除地址", "pathValues": {"id": "${flow.addrId}"}, "captures": []},
            ],
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    resp = report_client.post(
        "/api/flows/ai-generate/stream",
        json={
            "goal": "新增收货地址然后删除该地址",
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "autoIncludeLogin": True,
            "applySpecAssertions": True,
        },
    )
    assert resp.status_code == 200, resp.text
    events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
    stages = [e.get("stage") for e in events if e.get("type") == "progress"]
    assert "validate" in stages and "endpoints_ready" in stages and "generate_flow" in stages and "auto_wire" in stages
    assert events[-1]["type"] == "done"
    draft = events[-1]["result"]
    assert draft["name"] == "收货地址新增与删除闭环"
    assert len(draft["steps"]) == 3
    # Capture pointer auto-corrected from /id -> /data/id
    assert draft["steps"][1]["captures"][0]["pointer"] == "/data/id"
    # Effective wire counted accurately (Step 2 -> Step 3: addrId)
    assert any(w["fromStep"] == 2 and w["toStep"] == 3 and w["variable"] == "addrId" for w in draft["wires"])
    # Required $.code == 0 assertions added per spec rules
    assert draft["assertionCount"] == 3
    assert any("自动补齐前置登录" in n for n in draft["notes"])
    assert any("/id → /data/id" in n for n in draft["notes"])


def test_recipe_templates_duplicate_bindings_and_dataset_crud(report_client, monkeypatch):
    # 1. Import CRUD endpoints so template discovery finds a paired Setup + Teardown recipe
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Fixture CRUD API", "version": "1.0"},
        "paths": {
            "/api/user/addresses": {
                "post": {
                    "tags": ["收货地址"],
                    "summary": "新增收货地址",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {
                        "type": "object", "required": ["city"], "properties": {"city": {"type": "string", "example": "北京"}},
                    }}}},
                    "responses": {"201": {"description": "Created", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer", "const": 0}, "data": {"type": "object", "properties": {"id": {"type": "integer"}}}},
                    }}}}},
                }
            },
            "/api/user/addresses/{id}": {
                "delete": {
                    "tags": ["收货地址"],
                    "summary": "删除收货地址",
                    "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {
                        "type": "object", "properties": {"code": {"type": "integer", "const": 0}},
                    }}}}},
                }
            },
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("fixture-crud.json", json.dumps(spec), "application/json")},
    ).status_code == 200

    # 2. Discover paired Setup + Teardown templates
    tpl_resp = report_client.get("/api/recipes/templates")
    assert tpl_resp.status_code == 200, tpl_resp.text
    tpls = tpl_resp.json()["items"]
    addr_tpl = next(t for t in tpls if t["resource"] == "address")
    assert addr_tpl["pointer"] == "/data/id"
    var_name = addr_tpl["variableName"]
    assert addr_tpl["setup"]["steps"][0]["captures"][0]["pointer"] == "/data/id"
    assert addr_tpl["teardown"]["steps"][0]["pathValues"]["id"] == f"${{setup.{var_name}}}"

    # 3. Create Setup + Teardown recipes from the template & verify duplicate + usedBy
    setup_res = report_client.post("/api/recipes", json=addr_tpl["setup"])
    assert setup_res.status_code == 200, setup_res.text
    setup_id = setup_res.json()["id"]
    td_res = report_client.post("/api/recipes", json=addr_tpl["teardown"])
    assert td_res.status_code == 200, td_res.text
    td_id = td_res.json()["id"]

    # Bind to a test plan to confirm usedBy shows up in GET /api/recipes
    env_id = report_client.get("/api/environments").json()["items"][0]["id"]
    suite_id = report_client.post("/api/suites", json={"name": "地址套件"}).json()["id"]
    plan_res = report_client.post("/api/plans", json={
        "name": "地址回归计划",
        "environmentId": env_id,
        "targetType": "suite",
        "targetIds": [suite_id],
        "setupRecipeId": setup_id,
        "teardownRecipeId": td_id,
    })
    assert plan_res.status_code == 200, plan_res.text
    listed = report_client.get("/api/recipes").json()["items"]
    setup_item = next(r for r in listed if r["id"] == setup_id)
    assert any("地址回归计划" in ref for ref in setup_item.get("usedBy", []))

    # Duplicate recipe
    dup_res = report_client.post(f"/api/recipes/{setup_id}/duplicate")
    assert dup_res.status_code == 200 and dup_res.json()["name"].endswith("(副本)")
    dup_id = dup_res.json()["id"]

    # Dry-run test endpoint (mock execute_recipe_steps so no live network call is needed)
    env_obj = report_client.get("/api/environments").json()["items"][0]
    assert report_client.put(f"/api/environments/{env_id}", json={
        "name": env_obj["name"],
        "baseUrl": "http://127.0.0.1:9999",
        "authType": "none",
        "variables": [],
    }).status_code == 200
    from backend.routers import recipes as recipes_router
    def fake_exec(steps, session, base_url, auth, variables, secrets, *, phase="setup"):
        variables[f"setup.{var_name}"] = "9876"
        return [{"phase": phase, "name": steps[0]["name"], "method": "POST", "path": "/api/user/addresses", "expectedStatus": 201, "actualStatus": 201, "durationMs": 12, "outcome": "passed"}]
    monkeypatch.setattr(recipes_router, "execute_recipe_steps", fake_exec)
    dry_res = report_client.post(f"/api/recipes/{setup_id}/test", json={})
    assert dry_res.status_code == 200, dry_res.text
    dry_body = dry_res.json()
    assert dry_body["passed"] is True
    assert dry_body["captured"].get(f"setup.{var_name}") == "9876"

    # Delete duplicated recipe
    assert report_client.delete(f"/api/recipes/{dup_id}").status_code == 200

    # 4. Dataset full CRUD: POST -> GET -> PUT -> DELETE
    ds_create = report_client.post("/api/datasets", json={
        "name": "地址边界数据集",
        "rows": [{"city": "北京", "phone": "13800138000"}],
    })
    assert ds_create.status_code == 200, ds_create.text
    ds_id = ds_create.json()["id"]

    ds_get = report_client.get(f"/api/datasets/{ds_id}")
    assert ds_get.status_code == 200
    assert ds_get.json()["rows"] == [{"city": "北京", "phone": "13800138000"}]

    ds_put = report_client.put(f"/api/datasets/{ds_id}", json={
        "name": "地址边界数据集-已更新",
        "rows": [{"city": "上海"}, {"city": "深圳"}],
    })
    assert ds_put.status_code == 200
    assert ds_put.json()["rowCount"] == 2
    assert ds_put.json()["name"] == "地址边界数据集-已更新"

    ds_del = report_client.delete(f"/api/datasets/{ds_id}")
    assert ds_del.status_code == 200
    assert report_client.get(f"/api/datasets/{ds_id}").status_code == 404


def test_path_param_negative_values_auth_override_and_cross_category_dedup(report_client, monkeypatch):
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Admin Coupon API", "version": "1.0"},
        "components": {"securitySchemes": {"BearerAuth": {"type": "http", "scheme": "bearer"}}},
        "paths": {
            "/api/admin/coupons/{coupon_id}": {
                "delete": {
                    "tags": ["后台优惠券"],
                    "summary": "删除未发行的优惠券草稿",
                    "security": [{"BearerAuth": []}],
                    "parameters": [{"name": "coupon_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {
                        "200": {"description": "成功", "content": {"application/json": {"schema": {"type": "object", "properties": {"code": {"type": "integer", "const": 0}}}}}},
                        "400": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 400 | 10001 | 路径参数 coupon_id 非整数 | 参数校验失败 | errors |"},
                        "401": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 401 | 10011 | 缺少 Authorization | 未认证 | null |\n| 401 | 10012 | accessToken 已过期 | 登录已过期 | null |"},
                        "403": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 403 | 10021 | 普通用户角色无权限 | 无操作权限 | null |"},
                        "404": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 404 | 10031 | 优惠券不存在 | 资源不存在 | null |"},
                        "409": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 409 | 30005 | 非草稿状态不可删除 | 只能删除草稿 | null |"},
                    },
                }
            }
        },
    }
    assert report_client.post(
        "/api/specs/import-file",
        files={"file": ("admin-coupon.json", json.dumps(spec), "application/json")},
    ).status_code == 200
    ep = next(e for e in report_client.get("/api/endpoints").json()["items"] if e["path"] == "/api/admin/coupons/{coupon_id}")

    # 1. Rule-based generation creates non-integer path param case (abc) and 404 nonexistent ID (999999999)
    r_rules = report_client.post(
        "/api/cases/generate",
        json={"endpointIds": [ep["id"]], "categories": ["正向场景", "参数校验", "权限校验", "异常处理"], "replaceExisting": True},
    )
    assert r_rules.status_code == 200, r_rules.text
    rule_cases = [c for c in report_client.get("/api/cases").json()["items"] if c["endpointId"] == ep["id"]]
    bad_path = next(c for c in rule_cases if c["category"] == "参数校验" and c["expectedStatus"] == 400)
    assert bad_path["pathValues"]["coupon_id"] == "abc"
    not_found = next(c for c in rule_cases if c["expectedStatus"] == 404)
    assert not_found["pathValues"]["coupon_id"] == "999999999"

    # 2. AI generation preserves pathValues, fixes missing pathValues on non-integer/404 cases,
    #    sets authOverride="none" ONLY for missing-auth cases, and deduplicates cross-category supplement error codes.
    def fake_complete(config, prompt):
        return json.dumps({
            "items": [
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_优惠券ID非整数_返回 400",
                    "category": "参数校验", "expectedStatus": 400, "expectedBusinessCode": 10001,
                    # Intentionally omit pathValues to verify deterministic guard fills "abc"
                },
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_显式非法路径ID_返回 400",
                    "category": "参数校验", "pathValues": {"coupon_id": "not-an-int"},
                    "expectedStatus": 400, "expectedBusinessCode": 10001,
                },
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_缺少Authorization_返回 401",
                    "category": "权限校验", "expectedStatus": 401, "expectedBusinessCode": 10011,
                },
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_accessToken已过期_返回 401",
                    "category": "权限校验", "expectedStatus": 401, "expectedBusinessCode": 10012,
                },
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_用户角色无权限_返回 403",
                    "category": "权限校验", "expectedStatus": 403, "expectedBusinessCode": 10021,
                },
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_优惠券不存在_返回 404",
                    "category": "异常处理", "expectedStatus": 404, "expectedBusinessCode": 10031,
                },
                {
                    "endpointId": ep["id"], "name": "[优惠券] 删除草稿_状态不是DRAFT_返回 409",
                    "category": "异常处理", "expectedStatus": 409, "expectedBusinessCode": 30005,
                },
            ]
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    r_ai = report_client.post(
        "/api/cases/generate",
        json={
            "endpointIds": [ep["id"]],
            "categories": ["参数校验", "权限校验", "异常处理"],
            "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
            "replaceExisting": True,
        },
    )
    assert r_ai.status_code == 200, r_ai.text
    ai_cases = [c for c in report_client.get("/api/cases").json()["items"] if c["endpointId"] == ep["id"]]
    # Deterministic guard turned omitted pathValues into "abc" (and kept explicit "not-an-int" if not deduped)
    c400 = [c for c in ai_cases if c["expectedStatus"] == 400]
    assert c400 and all(c["pathValues"]["coupon_id"] != "1" for c in c400)
    # 404 got 999999999
    c404 = next(c for c in ai_cases if c["expectedStatus"] == 404)
    assert c404["pathValues"]["coupon_id"] == "999999999"
    # authOverride="none" ONLY on missing Authorization (10011), NOT on expired token (10012) or forbidden role (10021)
    c10011 = [c for c in ai_cases if any(a.get("expected") == 10011 for a in c["assertions"])]
    c10012 = [c for c in ai_cases if any(a.get("expected") == 10012 for a in c["assertions"])]
    c10021 = [c for c in ai_cases if any(a.get("expected") == 10021 for a in c["assertions"])]
    c30005 = [c for c in ai_cases if any(a.get("expected") == 30005 for a in c["assertions"])]
    assert len(c10011) == 1 and c10011[0]["authOverride"] == "none"
    assert len(c10012) == 1 and c10012[0]["authOverride"] is None
    assert len(c10021) == 1 and c10021[0]["authOverride"] is None
    assert len(c30005) == 1


def test_login_endpoint_disambiguation_with_subsystem_login(report_client):
    from backend.runtime import rt
    from backend.services.execution import login_endpoint_for_run

    login_body = {"required": True, "content": {"application/json": {"schema": {
        "type": "object", "required": ["account", "password"],
        "properties": {"account": {"type": "string"}, "password": {"type": "string"}},
    }}}}
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Multi Login Mall API", "version": "1.0"},
        "components": {"securitySchemes": {"BearerAuth": {"type": "http", "scheme": "bearer"}}},
        "paths": {
            "/api/auth/login": {"post": {"summary": "用户登录", "security": [], "requestBody": login_body, "responses": {"200": {"description": "OK"}}}},
            "/api/logistics/login": {"post": {"summary": "物流独立登录", "security": [], "requestBody": login_body, "responses": {"200": {"description": "OK"}}}},
            "/api/admin/coupons/{coupon_id}": {"delete": {"summary": "删除优惠券草稿", "security": [{"BearerAuth": []}], "responses": {"200": {"description": "OK"}}}},
            "/api/logistics/shipments": {"get": {"summary": "物流列表", "security": [{"BearerAuth": []}], "responses": {"200": {"description": "OK"}}}},
        },
    }
    imp = report_client.post(
        "/api/specs/import-file",
        files={"file": ("multi-login.json", json.dumps(spec), "application/json")},
    )
    assert imp.status_code == 200, imp.text
    spec_id = next(e["specId"] for e in report_client.get("/api/endpoints").json()["items"] if e["path"] == "/api/logistics/login")

    with rt.db() as conn:
        # Regular/admin endpoint picks primary /api/auth/login instead of failing with 422
        path_admin, _ = login_endpoint_for_run(conn, [{"authSpecId": spec_id, "path": "/api/admin/coupons/{coupon_id}"}])
        assert path_admin == "/api/auth/login"
        # Logistics endpoint matches subsystem /api/logistics/login
        path_log, _ = login_endpoint_for_run(conn, [{"authSpecId": spec_id, "path": "/api/logistics/shipments"}])
        assert path_log == "/api/logistics/login"


def test_environment_real_gateway_health_check(report_client, monkeypatch):
    from backend.routers import environments as env_router

    env = report_client.get("/api/environments").json()["items"][0]
    assert report_client.put(f"/api/environments/{env['id']}", json={
        "name": env["name"],
        "baseUrl": "https://gateway.example.test",
        "authType": "bearer",
        "variables": [{"name": "account", "value": "user01", "secret": False}],
    }).status_code == 200

    class _FakeResp:
        def __init__(self, status_code: int):
            self.status_code = status_code

    class _FakeSession:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get(self, url, timeout=5.0, allow_redirects=True):
            if url == "https://gateway.example.test/health":
                return _FakeResp(200)
            return _FakeResp(404)

    monkeypatch.setattr(env_router, "direct_test_session", lambda: _FakeSession())
    res = report_client.post(f"/api/environments/{env['id']}/health")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["health"]["status"] == "healthy"
    assert body["health"]["healthy"] is True
    assert body["health"]["probePath"] == "/health"
    assert body["health"]["httpStatus"] == 200
    assert body["environment"]["health"]["status"] == "healthy"

    # Batch health-check persists and returns health for configured environments
    batch = report_client.post("/api/environments/health-check")
    assert batch.status_code == 200, batch.text
    refreshed = next(e for e in batch.json()["items"] if e["id"] == env["id"])
    assert refreshed["health"]["healthy"] is True


def test_spec_import_detects_and_syncs_auth_prerequisite_variables(report_client):
    # Reset active environment to bare state (authType=none, no variables)
    env = report_client.get("/api/environments").json()["items"][0]
    assert report_client.put(f"/api/environments/{env['id']}", json={
        "name": env["name"],
        "baseUrl": "https://mall.example.test",
        "authType": "none",
        "variables": [{"name": "account", "value": "user01", "secret": False}],
    }).status_code == 200

    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Auth Prerequisite API", "version": "1.0"},
        "components": {
            "securitySchemes": {
                "BearerAuth": {"type": "http", "scheme": "bearer", "description": "JWT accessToken"},
                "DevKey": {"type": "apiKey", "in": "header", "name": "X-Test-Key", "description": "开发测试密钥"},
            }
        },
        "paths": {
            "/api/auth/login": {"post": {"summary": "用户登录", "security": [], "responses": {"200": {"description": "OK"}}}},
            "/api/admin/coupons/{id}": {"delete": {"summary": "删除优惠券", "security": [{"BearerAuth": []}], "responses": {"200": {"description": "OK"}}}},
            "/api/dev/reset": {"post": {"summary": "重置数据", "security": [{"DevKey": []}], "responses": {"200": {"description": "OK"}}}},
        },
    }
    raw = json.dumps(spec).encode("utf-8")

    # 1. Preview identifies BearerAuth + DevKey, recognizes existing `account`, and flags missing prerequisites
    prev = report_client.post(
        "/api/specs/preview-file",
        files={"file": ("auth-prereq.json", raw, "application/json")},
    )
    assert prev.status_code == 200, prev.text
    auth_req = prev.json()["authRequirements"]
    assert auth_req["recommendedAuthType"] == "bearer"
    assert auth_req["authTypeMismatch"] is True
    assert auth_req["adminEndpointCount"] == 1
    assert auth_req["loginEndpoints"] == ["/api/auth/login"]
    missing_names = {v["name"] for v in auth_req["missingVariables"]}
    # `login_account` is already satisfied by existing `account=user01`!
    assert "login_account" not in missing_names
    assert {"login_password", "access_token", "x_test_key"} <= missing_names

    # 2. Confirm import with syncEnvAuth=true auto-adds missing variables and upgrades authType to bearer
    imp = report_client.post(
        "/api/specs/import-file",
        files={"file": ("auth-prereq.json", raw, "application/json")},
        data={"syncEnvAuth": "true"},
    )
    assert imp.status_code == 200, imp.text
    imp_body = imp.json()
    assert imp_body["envSync"]["updatedAuthType"] == "bearer"
    assert {"login_password", "access_token", "x_test_key"} <= set(imp_body["envSync"]["addedVariables"])

    updated_env = next(e for e in report_client.get("/api/environments").json()["items"] if e["id"] == env["id"])
    assert updated_env["authType"] == "bearer"
    var_names = {v["name"] for v in updated_env["variables"]}
    assert {"account", "login_password", "access_token", "x_test_key"} <= var_names
    # Existing non-secret variable preserved intact
    assert next(v for v in updated_env["variables"] if v["name"] == "account")["value"] == "user01"















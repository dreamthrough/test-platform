"""Tests for the unified Agent Tools registry, HTTP invocation API, and MCP stdio server."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.agent_tools import ToolContext, ToolError, export_tools, invoke_tool
from backend.mcp_server import handle_mcp_request


@pytest.fixture
def tools_client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "tools.sqlite3")
    main.init_db()
    return TestClient(main.app)


def test_tool_registry_exports_all_formats(tools_client):
    generic = tools_client.get("/api/agent/tools").json()
    openai = tools_client.get("/api/agent/tools", params={"format": "openai"}).json()
    anthropic = tools_client.get("/api/agent/tools", params={"format": "anthropic"}).json()
    mcp = tools_client.get("/api/agent/tools", params={"format": "mcp"}).json()

    assert generic["count"] >= 12
    assert openai["count"] == generic["count"]
    assert anthropic["count"] == generic["count"]
    assert mcp["count"] == generic["count"]

    names = {item["name"] for item in generic["items"]}
    assert {
        "endpoint_search", "endpoint_get",
        "case_search", "case_get", "case_update",
        "run_list", "run_get",
        "env_list", "env_health_check",
        "spec_rule_get", "spec_rule_sync_memories",
        "memory_search", "memory_save",
    } <= names

    assert openai["items"][0]["type"] == "function"
    assert "input_schema" in anthropic["items"][0]
    assert "inputSchema" in mcp["items"][0]


def test_case_update_requires_confirmation_and_normalizes_assertions(tools_client):
    eps = tools_client.get("/api/endpoints").json()["items"]
    ep = eps[0]
    gen = tools_client.post("/api/cases/generate", json={"endpointIds": [ep["id"]], "categories": ["正向场景"]})
    assert gen.status_code == 200
    case_id = tools_client.get("/api/cases").json()["items"][0]["id"]

    # Without confirm=true, write tool flagged requires_confirmation returns 409
    blocked = tools_client.post(
        "/api/agent/tools/case_update/invoke",
        json={"arguments": {"caseId": case_id, "pathValues": {"id": "abc"}}},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "confirmation_required"

    # With confirm=true, updates pathValues and normalizes legacy assertion `path` -> `target`
    ok = tools_client.post(
        "/api/agent/tools/case_update/invoke",
        json={
            "confirm": True,
            "arguments": {
                "caseId": case_id,
                "pathValues": {"id": "abc"},
                "assertions": [{"type": "jsonpath", "path": "$.data.city", "operator": "eq", "expected": "北京"}],
            },
        },
    )
    assert ok.status_code == 200, ok.text
    updated = ok.json()["result"]["case"]
    assert updated["pathValues"] == {"id": "abc"}
    assert updated["assertions"][0]["target"] == "$.data.city"


def test_endpoint_get_run_get_and_memory_tools(tools_client):
    ep_res = tools_client.post("/api/agent/tools/endpoint_search/invoke", json={"arguments": {"limit": 5}})
    assert ep_res.status_code == 200
    first_ep_id = ep_res.json()["result"]["items"][0]["id"]

    detail = tools_client.post("/api/agent/tools/endpoint_get/invoke", json={"arguments": {"endpointId": first_ep_id}})
    assert detail.status_code == 200
    assert detail.json()["result"]["endpoint"]["id"] == first_ep_id

    # Seed a failed run report with root-path assertion mismatch -> candidatePath diagnosed
    with main.db() as conn:
        results = [{
            "id": "case-1", "name": "新增地址", "method": "POST", "path": "/api/user/addresses",
            "expectedStatus": 201, "actualStatus": 201, "outcome": "failed",
            "responsePreview": {"code": 0, "data": {"city": "北京"}, "accessToken": "secret-tok-123"},
            "assertionResults": [{
                "type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京",
                "actual": None, "passed": False, "message": "JSONPath 目标路径不存在",
            }],
        }]
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('abc123def456', '地址测试', 'cases', 'failed', 1, 0, 1, '测试环境', '2026-12-28T00:00:00+00:00', ?)""",
            (json.dumps(results, ensure_ascii=False),),
        )
    run_res = tools_client.post("/api/agent/tools/run_get/invoke", json={"arguments": {"runId": "abc123def456"}})
    assert run_res.status_code == 200
    body = run_res.json()["result"]
    assert "secret-tok-123" not in json.dumps(body)
    assert body["results"][0]["responsePreview"]["accessToken"] == "[已脱敏]"
    assert body["results"][0]["failedAssertions"][0]["candidatePath"] == "$.data.city"
    assert body["results"][0]["failedAssertions"][0]["candidatePassed"] is True

    # Memory save rejects plaintext secret literal
    rejected = tools_client.post(
        "/api/agent/tools/memory_save/invoke",
        json={"arguments": {"content": "测试账号密码是 Secret@9999"}},
    )
    assert rejected.status_code == 400


def test_mcp_stdio_protocol_handlers(tools_client):
    ro_ctx = ToolContext(project_id="default", user_id="mcp-test", allow_write=False, allow_execute=False)

    init_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, ro_ctx)
    assert init_resp["result"]["serverInfo"]["name"] == "api-test-agent"

    # Notifications produce no reply
    assert handle_mcp_request({"jsonrpc": "2.0", "method": "notifications/initialized"}, ro_ctx) is None

    list_resp = handle_mcp_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, ro_ctx)
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert "endpoint_search" in tool_names and "case_update" in tool_names

    # Read tool succeeds in read-only mode
    read_resp = handle_mcp_request(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "spec_rule_get", "arguments": {}}},
        ro_ctx,
    )
    assert read_resp["result"]["isError"] is False
    parsed = json.loads(read_resp["result"]["content"][0]["text"])
    assert "rules" in parsed

    # Write tool is blocked in read-only mode
    write_resp = handle_mcp_request(
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "case_update", "arguments": {"caseId": "x", "confirm": True}}},
        ro_ctx,
    )
    assert write_resp["result"]["isError"] is True
    assert "permission_denied" in write_resp["result"]["content"][0]["text"]


def test_agent_chat_tool_loop_and_offline_fix_proposal(tools_client, monkeypatch):
    ep = tools_client.get("/api/endpoints").json()["items"][0]
    assert tools_client.post("/api/cases/generate", json={"endpointIds": [ep["id"]], "categories": ["正向场景"]}).status_code == 200
    case_obj = tools_client.get("/api/cases").json()["items"][0]
    case_id = case_obj["id"]

    # 1. LLM calls read-only `spec_rule_get`, then proposes `case_update`
    step = {"n": 0}

    def fake_complete(config, prompt):
        step["n"] += 1
        data = json.loads(prompt)
        if step["n"] == 1:
            assert "availableTools" in data
            return json.dumps({"type": "call_tool", "toolName": "spec_rule_get", "toolArgs": {}})
        assert data["toolResults"][0]["tool"] == "spec_rule_get"
        return json.dumps({
            "type": "propose_tool",
            "toolName": "case_update",
            "toolArgs": {
                "caseId": case_id,
                "assertions": [{"type": "jsonpath", "target": "$.data.city", "operator": "eq", "expected": "北京"}],
            },
            "reason": "将断言路径从 $.city 修正为 $.data.city",
            "text": "已核对规范，建议修改断言路径为 $.data.city，请在下方确认应用。",
        })

    monkeypatch.setattr(main, "complete", fake_complete)
    chat_res = tools_client.post("/api/ai/chat", json={
        "goal": "帮我检查测试规范并修正用例断言路径",
        "llm": {"mode": "api", "baseUrl": "https://mock.test/v1", "model": "mock", "apiKey": "k"},
    })
    assert chat_res.status_code == 200, chat_res.text
    payload = chat_res.json()
    assert any(t["tool"] == "spec_rule_get" and t["ok"] for t in payload["toolTrace"])
    assert payload["pendingToolCalls"][0]["tool"] == "case_update"
    assert payload["pendingToolCalls"][0]["arguments"]["caseId"] == case_id

    # 2. Offline report analysis auto-proposes `case_update` when candidatePath passes
    assert tools_client.patch(
        f"/api/cases/{case_id}",
        json={"assertions": [{"type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京"}]},
    ).status_code == 200
    with main.db() as conn:
        results = [{
            "id": case_id, "name": case_obj["name"], "method": ep["method"], "path": ep["path"],
            "expectedStatus": 200, "actualStatus": 200, "outcome": "failed",
            "responsePreview": {"code": 0, "data": {"city": "北京"}},
            "assertionResults": [{
                "type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京",
                "actual": None, "passed": False, "message": "JSONPath 目标路径不存在",
            }],
        }]
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('feed12345678', '离线修复测试', 'cases', 'failed', 1, 0, 1, '测试环境', '2026-12-28T01:00:00+00:00', ?)""",
            (json.dumps(results, ensure_ascii=False),),
        )
    offline_res = tools_client.post("/api/ai/chat", json={"goal": "分析报告 feed12345678 的失败原因"})
    assert offline_res.status_code == 200, offline_res.text
    offline_calls = offline_res.json().get("pendingToolCalls") or []
    assert len(offline_calls) == 1
    assert offline_calls[0]["tool"] == "case_update"
    assert offline_calls[0]["arguments"]["assertions"][0]["target"] == "$.data.city"


def test_phase3_domain_tools_registered_and_callable(tools_client):
    listed = tools_client.get("/api/agent/tools").json()
    names = {item["name"] for item in listed["items"]}
    expected_phase3 = {
        "dep_graph_get",
        "flow_list",
        "flow_get",
        "recipe_discover_templates",
        "recipe_list",
        "dataset_list",
        "spec_diff_list",
        "spec_diff_get",
        "plan_list",
    }
    assert expected_phase3 <= names
    assert {"project_doc_list", "project_doc_get", "project_doc_save", "project_doc_search", "case_review", "coverage_gap_scan", "llm_usage_summary", "candidate_score", "defect_list", "defect_create", "ui_runtime_status", "ui_page_list", "ui_case_list", "ui_case_generate"} <= names
    assert listed["count"] == 36

    for tool_name in ("dep_graph_get", "flow_list", "recipe_discover_templates", "recipe_list", "dataset_list", "spec_diff_list", "plan_list", "project_doc_list", "case_review", "coverage_gap_scan", "llm_usage_summary", "defect_list", "ui_runtime_status", "ui_page_list", "ui_case_list"):
        res = tools_client.post(f"/api/agent/tools/{tool_name}/invoke", json={"arguments": {}})
        assert res.status_code == 200, f"{tool_name} failed: {res.text}"
        assert isinstance(res.json()["result"], dict)


def test_project_docs_crud_dedup_and_secret_guard(tools_client):
    prd_text = "# 订单状态机 PRD\n\n- 待支付订单允许取消\n- 仅 STAFF/ADMIN 角色可删除优惠券草稿"
    created = tools_client.post("/api/project-docs", json={
        "title": "订单与优惠券 PRD",
        "docType": "prd",
        "content": prd_text,
    })
    assert created.status_code == 200, created.text
    doc = created.json()
    assert doc["deduplicated"] is False
    doc_id = doc["id"]

    # Duplicate content deduplicates cleanly
    dup = tools_client.post("/api/project-docs", json={
        "title": "订单与优惠券 PRD（重复上传）",
        "docType": "prd",
        "content": prd_text,
    })
    assert dup.status_code == 200
    assert dup.json()["deduplicated"] is True
    assert dup.json()["id"] == doc_id

    # Upload markdown file
    up = tools_client.post(
        "/api/project-docs/upload",
        files={"file": ("rules.md", b"# Business Rules\nAll amounts are in cents.", "text/markdown")},
        data={"docType": "business_rule"},
    )
    assert up.status_code == 200, up.text
    assert up.json()["docType"] == "business_rule"

    # Plaintext secrets are rejected
    bad = tools_client.post("/api/project-docs", json={
        "title": "泄露测试",
        "docType": "other",
        "content": "管理员密码是 Secret@123456",
    })
    assert bad.status_code == 400

    # Tool layer read/write works
    listed = tools_client.post("/api/agent/tools/project_doc_list/invoke", json={"arguments": {}})
    assert listed.status_code == 200 and len(listed.json()["result"]["items"]) == 2
    detail = tools_client.post("/api/agent/tools/project_doc_get/invoke", json={"arguments": {"docId": doc_id}})
    assert detail.status_code == 200 and "STAFF/ADMIN" in detail.json()["result"]["content"]

    # Delete removes cleanly
    assert tools_client.delete(f"/api/project-docs/{doc_id}").status_code == 200
    assert tools_client.get(f"/api/project-docs/{doc_id}").status_code == 404




"""Tests for both LangGraph StateGraph agents: UI Automation Agent & API Test Agent."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.services.api_agent_graph import run_api_agent_graph
from backend.services.ui_graph import build_ui_agent_graph


@pytest.fixture
def graph_client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "graph.sqlite3")
    main.init_db()
    return TestClient(main.app)


def test_ui_agent_langgraph_heal_and_retry(graph_client):
    attempts = {"n": 0}

    def fake_explore(url, **_kwargs):
        return {
            "ok": True,
            "title": "商品列表",
            "url": url,
            "elements": [
                {"name": "搜索商品", "locatorType": "placeholder", "locatorValue": "搜索商品", "fallbackLocators": ["role=searchbox"]},
            ],
        }

    def fake_plan(**_kwargs):
        return [
            {"action": "goto", "target": "https://shop.mstest.vip/products", "description": "打开商品页"},
            {"action": "fill", "locatorType": "css", "target": "input.broken", "value": "手机", "description": "搜索商品"},
        ], "llm"

    def fake_execute(**kwargs):
        attempts["n"] += 1
        step2 = kwargs["steps"][1]
        if attempts["n"] == 1:
            return {
                "status": "failed",
                "durationMs": 50,
                "healedCount": 0,
                "stepResults": [
                    {"index": 1, "action": "goto", "target": "https://shop.mstest.vip/products", "actual": "https://shop.mstest.vip/products", "passed": True},
                    {"index": 2, "action": "fill", "target": "input.broken", "description": "搜索商品", "passed": False, "error": "not found"},
                ],
                "error": "not found",
            }
        assert step2["target"] == "搜索商品"
        return {
            "status": "passed",
            "durationMs": 60,
            "healedCount": 0,
            "stepResults": [
                {"index": 1, "action": "goto", "target": "https://shop.mstest.vip/products", "actual": "https://shop.mstest.vip/products", "passed": True},
                {"index": 2, "action": "fill", "target": "搜索商品", "description": "搜索商品", "passed": True},
            ],
            "error": None,
        }

    app = build_ui_agent_graph(explore_fn=fake_explore, plan_fn=fake_plan, execute_fn=fake_execute)
    final = app.invoke({
        "project_id": "default",
        "user_id": "qa-1",
        "goal": "打开商品页搜索手机",
        "start_url": "https://shop.mstest.vip/products",
        "max_attempts": 2,
        "save_assets": True,
        "graph_trace": [],
        "heal_suggestions": [],
    })
    nodes = [t["node"] for t in final["graph_trace"]]
    assert nodes == ["explore", "plan", "run", "heal", "run", "sync_assets"]
    assert final["run_outcome"]["status"] == "passed"
    assert len(final["heal_suggestions"]) == 1
    assert final["heal_suggestions"][0]["to"] == "placeholder=搜索商品"
    assert final["synced"]["syncedPages"] >= 1


def test_api_agent_langgraph_tool_loop_and_confirm_guard(graph_client):
    turn = {"n": 0}

    def fake_complete(_cfg, prompt):
        turn["n"] += 1
        data = json.loads(prompt)
        if turn["n"] == 1:
            return json.dumps({"type": "call_tool", "toolName": "spec_rule_get", "toolArgs": {}})
        assert data["toolResults"][0]["tool"] == "spec_rule_get"
        return json.dumps({
            "type": "propose_tool",
            "toolName": "defect_create",
            "toolArgs": {"title": "LangGraph 发现的缺陷", "severity": "major"},
            "reason": "需要人工确认提单",
            "text": "已核对规范并准备创建缺陷，请确认。",
        })

    out = run_api_agent_graph(
        project_id="default",
        user_id="qa-1",
        goal="核对测试规范并提单",
        llm_config={"model": "mock-graph-model"},
        complete_fn=fake_complete,
        max_steps=4,
    )
    assert out["framework"] == "langgraph"
    assert [t["node"] for t in out["graphTrace"]] == [
        "load_context", "reason", "execute_tool", "reason", "finalize",
    ]
    assert out["toolTrace"][0]["tool"] == "spec_rule_get" and out["toolTrace"][0]["ok"] is True
    assert out["pendingToolCalls"][0]["tool"] == "defect_create"
    assert "确认" in out["reply"]


def test_triage_heal_graph_all_branches(graph_client):
    # 1. stale_case branch -> proposes case_update with $.data.city
    with main.db() as conn:
        stale_res = [{
            "id": "c-stale", "name": "新增地址", "method": "POST", "path": "/api/user/addresses",
            "expectedStatus": 201, "actualStatus": 201, "outcome": "failed",
            "responsePreview": {"code": 0, "data": {"city": "北京"}},
            "assertionResults": [{
                "type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京",
                "actual": None, "passed": False, "message": "JSONPath 目标路径不存在",
            }],
        }]
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('tri-stale-01', '包裹路径失败', 'cases', 'failed', 1, 0, 1, '测试环境', '2026-12-29T00:00:00+00:00', ?)""",
            (json.dumps(stale_res, ensure_ascii=False),),
        )
    r1 = graph_client.post("/api/agent/graphs/triage-heal", json={"runId": "tri-stale-01"})
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["classification"] == "stale_case"
    assert [t["node"] for t in b1["graphTrace"]] == ["fetch_evidence", "classify", "propose_patch"]
    assert b1["pendingToolCalls"][0]["tool"] == "case_update"
    assert b1["pendingToolCalls"][0]["arguments"]["assertions"][0]["target"] == "$.data.city"

    # 2. auth_env branch -> NEVER proposes changing expected status to 403
    with main.db() as conn:
        auth_res = [{
            "id": "c-auth", "name": "删除优惠券", "method": "DELETE", "path": "/api/admin/coupons/abc",
            "expectedStatus": 400, "actualStatus": 403, "outcome": "failed",
            "responsePreview": {"code": 10021, "message": "无权限"},
        }]
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('tri-auth-01', '权限拒绝', 'cases', 'failed', 1, 0, 1, '测试环境', '2026-12-29T00:01:00+00:00', ?)""",
            (json.dumps(auth_res, ensure_ascii=False),),
        )
    r2 = graph_client.post("/api/agent/graphs/triage-heal", json={"runId": "tri-auth-01"})
    assert r2.status_code == 200
    assert r2.json()["classification"] == "auth_env"
    assert [t["node"] for t in r2.json()["graphTrace"]] == ["fetch_evidence", "classify", "check_env"]
    assert r2.json()["pendingToolCalls"] == []

    # 3. bug branch -> proposes defect_create (critical for 500)
    with main.db() as conn:
        bug_res = [{
            "id": "c-bug", "name": "创建订单", "method": "POST", "path": "/api/orders",
            "expectedStatus": 201, "actualStatus": 500, "outcome": "failed",
            "responsePreview": {"code": 10051, "message": "服务器内部错误"},
        }]
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('tri-bug-01', '服务500', 'cases', 'failed', 1, 0, 1, '测试环境', '2026-12-29T00:02:00+00:00', ?)""",
            (json.dumps(bug_res, ensure_ascii=False),),
        )
    r3 = graph_client.post("/api/agent/graphs/triage-heal", json={"runId": "tri-bug-01"})
    assert r3.status_code == 200
    assert r3.json()["classification"] == "bug"
    assert [t["node"] for t in r3.json()["graphTrace"]] == ["fetch_evidence", "classify", "propose_defect"]
    assert r3.json()["pendingToolCalls"][0]["tool"] == "defect_create"
    assert r3.json()["pendingToolCalls"][0]["arguments"]["severity"] == "critical"


def test_case_gen_gate_graph_rewrites_until_accepted(graph_client):
    ep = graph_client.get("/api/endpoints").json()["items"][0]
    res = graph_client.post("/api/agent/graphs/case-gen-gate", json={
        "endpointId": ep["id"],
        "goal": "验证正向返回与业务字段",
        "threshold": 0.90,
        "maxAttempts": 3,
    })
    assert res.status_code == 200, res.text
    body = res.json()
    nodes = [t["node"] for t in body["graphTrace"]]
    assert nodes == ["load_context", "generate_draft", "score_gate", "rewrite_draft", "score_gate", "finalize"]
    assert body["history"][0]["score"] == 0.60 and body["history"][0]["accepted"] is False
    assert body["accepted"] is True
    assert body["score"]["score"] >= 0.90
    targets = {a["target"] for a in body["candidate"]["assertions"]}
    assert "$.code" in targets
    assert any(t.startswith("$.data") for t in targets)


def test_release_gate_graph_parallel_fan_out(graph_client):
    # Clean workspace -> no blockers
    r1 = graph_client.post("/api/agent/graphs/release-gate")
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    node_names = {t["node"] for t in b1["graphTrace"]}
    assert {"start", "check_spec_diff", "check_coverage", "check_case_quality", "check_env", "decide_gate"} <= node_names
    assert b1["decision"] in {"go", "warn"}

    # Add a critical open defect -> gate flips to no_go
    graph_client.post("/api/defects", json={"title": "阻断性下单故障", "severity": "critical"})
    r2 = graph_client.post("/api/agent/graphs/release-gate")
    assert r2.status_code == 200
    assert r2.json()["decision"] == "no_go"
    assert any("critical/blocker" in msg for msg in r2.json()["blockers"])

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

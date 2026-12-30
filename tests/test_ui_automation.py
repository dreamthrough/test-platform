"""Tests for Playwright UI automation API, step generation, and graceful runtime degradation."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import main


@pytest.fixture
def ui_client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "ui.sqlite3")
    main.init_db()
    return TestClient(main.app)


def test_ui_status_and_page_element_crud(ui_client):
    st = ui_client.get("/api/ui/status")
    assert st.status_code == 200
    assert "installed" in st.json()
    assert st.json()["engine"] == "playwright"

    page = ui_client.post("/api/ui/pages", json={"name": "登录页", "urlPath": "/login", "description": "用户登录入口"})
    assert page.status_code == 200, page.text
    page_id = page.json()["id"]

    elem = ui_client.post("/api/ui/elements", json={
        "pageId": page_id,
        "name": "登录按钮",
        "locatorType": "css",
        "locatorValue": 'button[type="submit"]',
        "fallbackLocators": ["text=登录", "role=button"],
    })
    assert elem.status_code == 200, elem.text
    assert elem.json()["fallbackLocators"] == ["text=登录", "role=button"]

    listed = ui_client.get("/api/ui/elements", params={"pageId": page_id})
    assert listed.status_code == 200 and len(listed.json()["items"]) == 1

    assert ui_client.delete(f"/api/ui/pages/{page_id}").status_code == 200
    assert ui_client.get("/api/ui/elements", params={"pageId": page_id}).json()["items"] == []


def test_ui_case_ai_generate_and_graceful_run(ui_client):
    gen = ui_client.post("/api/ui/cases/generate", json={
        "goal": "打开登录页，输入账号密码点击登录并校验跳转",
        "startUrl": "/login",
        "save": True,
    })
    assert gen.status_code == 200, gen.text
    case = gen.json()
    assert case["saved"] is True
    assert any(s["action"] == "fill" and s["value"] == "${login_account}" for s in case["steps"])
    assert any(s["action"] == "click" for s in case["steps"])

    run = ui_client.post(f"/api/ui/cases/{case['id']}/run", json={"baseUrl": "https://example.com", "headless": True})
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["caseId"] == case["id"]
    assert body["status"] in {"unavailable", "passed", "failed"}

    runs = ui_client.get("/api/ui/runs", params={"caseId": case["id"]})
    assert runs.status_code == 200 and len(runs.json()["items"]) == 1

    # Step editing via PATCH
    patched = ui_client.patch(f"/api/ui/cases/{case['id']}", json={"name": "已编辑登录用例", "steps": case["steps"][:2]})
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "已编辑登录用例"
    assert len(patched.json()["steps"]) == 2

    # UI Agent tool ui_case_generate requires confirmation
    blocked = ui_client.post("/api/agent/tools/ui_case_generate/invoke", json={"arguments": {"goal": "搜索商品"}})
    assert blocked.status_code == 409
    preview = ui_client.post("/api/agent/tools/ui_case_generate/invoke", json={"confirm": True, "arguments": {"goal": "搜索商品", "save": False}})
    assert preview.status_code == 200
    assert preview.json()["result"]["saved"] is False
    assert len(preview.json()["result"]["steps"]) >= 3

    assert ui_client.delete(f"/api/ui/cases/{case['id']}").status_code == 200


def test_ui_run_auto_syncs_pages_and_elements(ui_client, monkeypatch):
    from backend.routers import ui_automation

    created = ui_client.post("/api/ui/cases", json={
        "name": "商品页冒烟",
        "startUrl": "https://shop.mstest.vip/products",
        "steps": [
            {"action": "goto", "target": "https://shop.mstest.vip/products", "description": "打开商品页"},
            {"action": "fill", "locatorType": "css", "target": "input.search", "fallbackLocators": ["role=searchbox"], "value": "手机", "description": "输入搜索词"},
        ],
    }).json()

    def fake_exec(**_kwargs):
        return {
            "status": "passed",
            "durationMs": 120,
            "healedCount": 1,
            "stepResults": [
                {"index": 1, "action": "goto", "description": "打开商品页", "target": "https://shop.mstest.vip/products", "actual": "https://shop.mstest.vip/products", "passed": True},
                {"index": 2, "action": "fill", "description": "输入搜索词", "target": "input.search", "healed": {"from": "css=input.search", "to": "role=searchbox"}, "passed": True},
            ],
            "error": None,
        }

    monkeypatch.setattr(ui_automation, "execute_ui_case", fake_exec)
    run = ui_client.post(f"/api/ui/cases/{created['id']}/run", json={"headless": True})
    assert run.status_code == 200, run.text
    assert run.json()["syncedPages"] == 1
    assert run.json()["syncedElements"] == 1

    pages = ui_client.get("/api/ui/pages").json()["items"]
    assert any(p["urlPath"] == "/products" for p in pages)
    elems = ui_client.get("/api/ui/elements").json()["items"]
    assert elems[0]["locatorValue"] == "input.search"
    assert "role=searchbox" in elems[0]["fallbackLocators"]


def test_ui_memories_isolated_and_explore_syncs(ui_client, monkeypatch):
    from backend.routers import ui_automation

    # UI memories are scoped under ui:<project_id> and reject plaintext secrets
    saved = ui_client.post("/api/ui/memories", json={"content": "搜索框优先使用 placeholder=搜索商品"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["scope"] == "ui:default"

    bad = ui_client.post("/api/ui/memories", json={"content": "账号密码是 Secret@9999"})
    assert bad.status_code == 400

    listed = ui_client.get("/api/ui/memories").json()
    assert listed["scope"] == "ui:default"
    assert len(listed["items"]) == 1

    # Mock Playwright live exploration -> upserts page & interactive elements
    def fake_explore(url, **_kwargs):
        return {
            "ok": True,
            "status": "ok",
            "title": "商品列表",
            "url": "https://shop.mstest.vip/products",
            "elements": [
                {"name": "搜索商品", "tag": "input", "locatorType": "placeholder", "locatorValue": "搜索商品", "fallbackLocators": ["role=textbox"]},
                {"name": "立即购买", "tag": "button", "locatorType": "text", "locatorValue": "立即购买", "fallbackLocators": ["role=button"]},
            ],
            "consoleErrors": [],
            "failedRequests": [],
        }

    monkeypatch.setattr(ui_automation, "explore_ui_page", fake_explore)
    exp = ui_client.post("/api/ui/explore", json={"url": "https://shop.mstest.vip/products"})
    assert exp.status_code == 200, exp.text
    assert exp.json()["syncedElements"] == 2
    assert any(p["name"] == "商品列表" and p["urlPath"] == "/products" for p in ui_client.get("/api/ui/pages").json()["items"])


def test_ui_llm_planner_and_persisted_diagnostics(ui_client, monkeypatch):
    from backend.routers import ui_automation
    from backend.services.ui_runner import plan_ui_steps_with_llm

    # 1. LLM planner uses real explored elements + isolated UI memories and logs usage
    captured = {}

    def fake_complete(_cfg, prompt):
        captured["payload"] = prompt
        return '```json\n[{"action":"goto","target":"https://shop.mstest.vip/products","description":"打开商品页"},{"action":"click","locatorType":"testid","target":"nav-seckill","description":"点击限时秒杀"},{"action":"screenshot","description":"截图"}]\n```'

    steps, mode = plan_ui_steps_with_llm(
        project_id="default",
        goal="打开商品页点击限时秒杀",
        start_url="https://shop.mstest.vip/products",
        elements=[{"name": "限时秒杀", "locatorType": "testid", "locatorValue": "nav-seckill", "fallbackLocators": ["text=限时秒杀"]}],
        memories=["秒杀按钮优先使用 testid"],
        llm_config={"model": "mock-ui-model"},
        complete_fn=fake_complete,
    )
    assert mode == "llm"
    assert len(steps) == 3
    assert steps[1]["target"] == "nav-seckill"
    assert "秒杀按钮优先使用 testid" in captured["payload"]
    assert "nav-seckill" in captured["payload"]

    # 2. consoleErrors and failedRequests are persisted on ui_runs
    created = ui_client.post("/api/ui/cases", json={
        "name": "诊断持久化验证",
        "startUrl": "https://shop.mstest.vip/products",
        "steps": [{"action": "goto", "target": "https://shop.mstest.vip/products", "description": "打开"}],
    }).json()

    def fake_exec(**_kwargs):
        return {
            "status": "failed",
            "durationMs": 95,
            "healedCount": 0,
            "stepResults": [{"index": 1, "action": "goto", "description": "打开", "passed": False, "error": "boom"}],
            "consoleErrors": ["TypeError: cannot read property 'id' of undefined"],
            "failedRequests": [{"url": "https://shop.mstest.vip/api/products", "status": 500}],
            "error": "boom",
        }

    monkeypatch.setattr(ui_automation, "execute_ui_case", fake_exec)
    run = ui_client.post(f"/api/ui/cases/{created['id']}/run", json={"headless": True})
    assert run.status_code == 200, run.text
    runs = ui_client.get("/api/ui/runs", params={"caseId": created["id"]}).json()["items"]
    assert runs[0]["consoleErrors"] == ["TypeError: cannot read property 'id' of undefined"]
    assert runs[0]["failedRequests"] == [{"url": "https://shop.mstest.vip/api/products", "status": 500}]


def test_ui_adopt_healed_locator(ui_client):
    page = ui_client.post("/api/ui/pages", json={"name": "商品页", "urlPath": "/products"}).json()
    elem = ui_client.post("/api/ui/elements", json={
        "pageId": page["id"],
        "name": "搜索框",
        "locatorType": "css",
        "locatorValue": "input.old-search",
        "fallbackLocators": ["placeholder=搜索商品"],
    }).json()

    res = ui_client.post("/api/ui/elements/adopt-heal", json={
        "fromLocator": "css=input.old-search",
        "toLocator": "placeholder=搜索商品",
    })
    assert res.status_code == 200, res.text
    assert res.json()["updated"] == 1

    refreshed = ui_client.get("/api/ui/elements", params={"pageId": page["id"]}).json()["items"][0]
    assert refreshed["id"] == elem["id"]
    assert refreshed["locatorType"] == "placeholder"
    assert refreshed["locatorValue"] == "搜索商品"
    assert "css=input.old-search" in refreshed["fallbackLocators"]

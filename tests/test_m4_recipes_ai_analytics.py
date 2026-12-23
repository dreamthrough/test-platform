from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.pytest_harness.test_generated import execute_recipe_steps
from backend.services.queue import claim_next_job


@pytest.fixture()
def m4_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("WORKER_MODE", "external")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "m4-test-secret-key-for-unit-tests")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "m4.sqlite3")
    main.init_db()
    with TestClient(main.app) as client:
        yield client


def test_setup_and_teardown_recipes_crud_plan_binding_and_execution(m4_client):
    assert m4_client.put(
        "/api/environments/test",
        json={"name": "测试环境", "baseUrl": "https://shop.internal", "authType": "none"},
    ).status_code == 200
    ep = m4_client.get("/api/endpoints").json()["items"][0]
    assert m4_client.post("/api/cases/generate", json={"endpointIds": [ep["id"]], "categories": ["正向场景"]}).status_code == 200
    case_id = m4_client.get("/api/cases").json()["items"][0]["id"]

    setup_resp = m4_client.post(
        "/api/recipes",
        json={
            "name": "前置创建订单",
            "kind": "setup",
            "steps": [
                {
                    "name": "创建临时订单",
                    "method": "POST",
                    "path": "/orders",
                    "body": {"amount": 100},
                    "expectedStatus": 201,
                    "captures": [{"name": "orderId", "pointer": "/data/id", "secret": False}],
                }
            ],
        },
    )
    assert setup_resp.status_code == 200, setup_resp.text
    setup_id = setup_resp.json()["id"]

    teardown_resp = m4_client.post(
        "/api/recipes",
        json={
            "name": "后置清理订单",
            "kind": "teardown",
            "steps": [
                {
                    "name": "删除临时订单",
                    "method": "DELETE",
                    "path": "/orders/${setup.orderId}",
                    "expectedStatus": 200,
                }
            ],
        },
    )
    assert teardown_resp.status_code == 200, teardown_resp.text
    teardown_id = teardown_resp.json()["id"]

    # Bind setup & teardown recipes to a test plan and verify enqueued worker job receives both hooks
    plan = m4_client.post(
        "/api/plans",
        json={
            "name": "带造数清理的回归计划",
            "environmentId": "test",
            "targetType": "cases",
            "targetIds": [case_id],
            "setupRecipeId": setup_id,
            "teardownRecipeId": teardown_id,
        },
    ).json()
    assert plan["setupRecipeId"] == setup_id
    assert plan["teardownRecipeId"] == teardown_id

    trig = m4_client.post(f"/api/plans/{plan['id']}/trigger", json={})
    assert trig.status_code == 200, trig.text
    with main.db() as conn:
        job = claim_next_job(conn, "worker-m4")
    assert job is not None
    env_payload = job["payload"]["env_payload"]
    assert len(env_payload["setup_steps"]) == 1
    assert len(env_payload["teardown_steps"]) == 1

    # Execute setup -> capture `setup.orderId` -> execute teardown using `${setup.orderId}`
    calls: list[tuple[str, str]] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.headers = {"Content-Type": "application/json"}

        def json(self):
            return self._payload

    class FakeSession:
        def request(self, method, url, **kwargs):
            calls.append((method, url))
            if method == "POST":
                return FakeResp(201, {"code": 0, "data": {"id": "ORD-999"}})
            return FakeResp(200, {"code": 0, "deleted": True})

    variables: dict[str, str] = {}
    secrets: list[str] = []
    setup_results = execute_recipe_steps(
        env_payload["setup_steps"], FakeSession(), "https://shop.internal", {"mode": "none"}, variables, secrets, phase="setup"
    )
    assert setup_results[0]["outcome"] == "passed"
    assert variables["setup.orderId"] == "ORD-999"

    teardown_results = execute_recipe_steps(
        env_payload["teardown_steps"], FakeSession(), "https://shop.internal", {"mode": "none"}, variables, secrets, phase="teardown"
    )
    assert teardown_results[0]["outcome"] == "passed"
    assert calls == [
        ("POST", "https://shop.internal/orders"),
        ("DELETE", "https://shop.internal/orders/ORD-999"),
    ]

    # Deleting recipe cleanly unbinds references on test_plans
    assert m4_client.delete(f"/api/recipes/{setup_id}").status_code == 200
    plans = m4_client.get("/api/plans").json()["items"]
    assert plans[0]["setupRecipeId"] is None
    assert plans[0]["teardownRecipeId"] == teardown_id


def test_ai_enhanced_diagnosis_and_safety_guardrails(m4_client, monkeypatch):
    # Configure project default AI provider
    prov = m4_client.post(
        "/api/ai/providers",
        json={
            "name": "Team GPT",
            "baseUrl": "https://llm.internal/v1",
            "model": "gpt-4o-mini",
            "apiKey": "sk-team-secret-key",
            "isDefault": True,
        },
    )
    assert prov.status_code == 200, prov.text

    eps = m4_client.get("/api/endpoints").json()["items"]
    assert m4_client.post(
        "/api/cases/generate",
        json={"endpointIds": [eps[0]["id"], eps[1]["id"]], "categories": ["正向场景"]},
    ).status_code == 200
    cases = m4_client.get("/api/cases").json()["items"]
    case_ok, case_500 = cases[0], cases[1]

    run_id = uuid.uuid4().hex[:12]
    results = [
        {
            "id": case_ok["id"],
            "name": case_ok["name"],
            "outcome": "failed",
            "method": case_ok["method"],
            "path": case_ok["path"],
            "expectedStatus": 200,
            "actualStatus": 400,
            "message": "HTTP 400: query param pageSize required",
        },
        {
            "id": case_500["id"],
            "name": case_500["name"],
            "outcome": "failed",
            "method": case_500["method"],
            "path": case_500["path"],
            "expectedStatus": 200,
            "actualStatus": 500,
            "message": "HTTP 500 NullPointerException",
        },
    ]
    with main.db() as conn:
        conn.execute(
            """INSERT INTO runs
               (id, project_id, status, case_total, pass_count, fail_count, environment_name, started_at, finished_at, results_json, name, kind)
               VALUES (?, 'default', 'failed', 2, 0, 2, '测试环境', ?, ?, ?, 'AI 诊断回归', 'cases')""",
            (run_id, main.now(), main.now(), json.dumps(results, ensure_ascii=False)),
        )

    ai_calls = []

    def fake_complete(config, prompt):
        ai_calls.append(prompt)
        return json.dumps({
            "classification": "stale_case",
            "confidence": "high",
            "summary": "缺少必填查询参数 pageSize",
            "reasoning": "接口返回提示缺少 pageSize 参数，建议补充 query.pageSize=20",
            "patch": {
                "query": {"pageSize": 20},
                "dangerous_field": "must_be_stripped",
            },
        })

    monkeypatch.setattr(main, "complete", fake_complete)

    diag = m4_client.post(f"/api/runs/{run_id}/diagnose", json={"useAi": True})
    assert diag.status_code == 200, diag.text
    proposals = {p["caseId"]: p for p in diag.json()["items"]}

    # AI was invoked ONLY for the 400 case, NEVER for the 500 server crash!
    assert len(ai_calls) == 1
    assert proposals[case_ok["id"]]["classification"] == "stale_case"
    assert "[AI 增强诊断]" in proposals[case_ok["id"]]["reasoning"]
    assert proposals[case_ok["id"]]["patch"] == {"query": {"pageSize": 20}}
    assert "dangerous_field" not in proposals[case_ok["id"]]["patch"]

    assert proposals[case_500["id"]]["classification"] == "service_bug"
    assert proposals[case_500["id"]]["patch"] == {}


def test_analytics_trends_p95_latency_and_flaky_cases(m4_client):
    now_iso = main.now()
    r1 = [
        {"id": "c-flaky", "name": "下单接口", "outcome": "passed", "method": "POST", "path": "/orders", "durationMs": 120},
        {"id": "c-slow", "name": "报表查询", "outcome": "passed", "method": "GET", "path": "/reports", "durationMs": 850},
    ]
    r2 = [
        {"id": "c-flaky", "name": "下单接口", "outcome": "failed", "method": "POST", "path": "/orders", "durationMs": 220},
        {"id": "c-slow", "name": "报表查询", "outcome": "passed", "method": "GET", "path": "/reports", "durationMs": 1400},
    ]
    with main.db() as conn:
        conn.execute(
            """INSERT INTO runs
               (id, project_id, status, case_total, pass_count, fail_count, environment_name, started_at, finished_at, results_json, name, kind)
               VALUES (?, 'default', 'passed', 2, 2, 0, '测试环境', ?, ?, ?, 'Run 1', 'cases')""",
            ("run000000001", now_iso, now_iso, json.dumps(r1, ensure_ascii=False)),
        )
        conn.execute(
            """INSERT INTO runs
               (id, project_id, status, case_total, pass_count, fail_count, environment_name, started_at, finished_at, results_json, name, kind)
               VALUES (?, 'default', 'failed', 2, 1, 1, '测试环境', ?, ?, ?, 'Run 2', 'cases')""",
            ("run000000002", now_iso, now_iso, json.dumps(r2, ensure_ascii=False)),
        )

    resp = m4_client.get("/api/analytics/trends?days=7")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["summary"]["totalRuns"] == 2
    assert data["summary"]["avgPassRate"] == 75.0
    assert data["summary"]["flakyCaseCount"] == 1
    assert data["summary"]["p50LatencyMs"] == 220.0
    assert data["summary"]["p95LatencyMs"] == 1400.0

    # Slowest endpoint should rank GET /reports first
    assert data["slowestEndpoints"][0]["path"] == "/reports"
    assert data["slowestEndpoints"][0]["p95Ms"] == 1400.0

    # Top failing case should flag c-flaky as flaky=True
    assert data["topFailingCases"][0]["caseId"] == "c-flaky"
    assert data["topFailingCases"][0]["flaky"] is True
    assert data["topFailingCases"][0]["failRate"] == 50.0

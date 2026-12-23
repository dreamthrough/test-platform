from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.pytest_harness.assertions import (
    evaluate_assertions,
    extract_jsonpath,
    validate_assertions_payload,
    validate_json_schema,
)


class _DummyResponse:
    def __init__(self, status_code: int, payload, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {"Content-Type": "application/json; charset=utf-8"}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@pytest.fixture()
def m3_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("WORKER_MODE", "external")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "m3-test-secret-key-for-unit-tests")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "m3.sqlite3")
    main.init_db()
    with TestClient(main.app) as client:
        yield client


def test_assertion_engine_jsonpath_header_latency_and_schema():
    data = {
        "code": 0,
        "data": {
            "orderNo": "ORD-2026-001",
            "total": 199.5,
            "items": [
                {"skuId": 101, "price": 99.5},
                {"skuId": 102, "price": 100.0},
            ],
        },
    }
    assert extract_jsonpath(data, "$.data.orderNo") == (True, "ORD-2026-001")
    assert extract_jsonpath(data, "$.data.items[1].skuId") == (True, 102)
    assert extract_jsonpath(data, "$.data.items[*].skuId") == (True, [101, 102])
    assert extract_jsonpath(data, "$.data.missing") == (False, None)

    schema = {
        "type": "object",
        "required": ["code", "data"],
        "properties": {
            "code": {"type": "integer", "enum": [0]},
            "data": {
                "type": "object",
                "required": ["orderNo", "items"],
                "properties": {
                    "orderNo": {"type": "string", "pattern": "^ORD-"},
                    "items": {"type": "array", "minItems": 1},
                },
            },
        },
    }
    assert validate_json_schema(data, schema) == []

    resp = _DummyResponse(200, data, headers={"Content-Type": "application/json", "X-Trace-Id": "trace-abc"})
    rules = validate_assertions_payload([
        {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 0},
        {"type": "jsonpath", "target": "$.data.orderNo", "operator": "regex", "expected": "^ORD-\\d{4}-"},
        {"type": "jsonpath", "target": "$.data.total", "operator": "gt", "expected": 100},
        {"type": "jsonpath", "target": "$.data.items", "operator": "len_gte", "expected": 2},
        {"type": "header", "target": "x-trace-id", "operator": "contains", "expected": "trace-"},
        {"type": "latency_ms", "operator": "lte", "expected": 500},
        {"type": "schema", "target": "$", "expected": schema},
    ])
    ok, results, messages = evaluate_assertions(resp, 120.5, rules)
    assert ok is True
    assert messages == []
    assert len(results) == 7
    assert all(r["passed"] for r in results)

    # Failing assertions produce clear diagnostics
    failing_rules = validate_assertions_payload([
        {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 1},
        {"type": "latency_ms", "operator": "lte", "expected": 50},
    ])
    ok2, results2, messages2 = evaluate_assertions(resp, 120.5, failing_rules)
    assert ok2 is False
    assert len(messages2) == 2
    assert not results2[0]["passed"]
    assert not results2[1]["passed"]


def test_case_assertions_api_validation_and_persistence(m3_client):
    endpoints = m3_client.get("/api/endpoints").json()["items"]
    ep = endpoints[0]
    assert m3_client.post("/api/cases/generate", json={"endpointIds": [ep["id"]], "categories": ["正向场景"]}).status_code == 200
    case = m3_client.get("/api/cases").json()["items"][0]

    # Invalid JSONPath rejected with 400
    bad = m3_client.patch(
        f"/api/cases/{case['id']}",
        json={"assertions": [{"type": "jsonpath", "target": "no_dollar", "operator": "eq", "expected": 1}]},
    )
    assert bad.status_code == 400

    # Valid assertions persisted and echoed
    valid = m3_client.patch(
        f"/api/cases/{case['id']}",
        json={
            "assertions": [
                {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 0},
                {"type": "latency_ms", "operator": "lte", "expected": 800},
            ]
        },
    )
    assert valid.status_code == 200, valid.text
    assert len(valid.json()["assertions"]) == 2
    fetched = next(item for item in m3_client.get("/api/cases").json()["items"] if item["id"] == case["id"])
    assert fetched["assertions"][0]["target"] == "$.code"
    assert fetched["assertions"][1]["type"] == "latency_ms"


def test_spec_diff_detects_breaking_changes_and_impacted_cases(m3_client):
    spec_v1 = {
        "openapi": "3.0.3",
        "info": {"title": "Billing API", "version": "1.0"},
        "paths": {
            "/v1/invoices": {
                "post": {
                    "summary": "创建账单",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["amount"],
                                    "properties": {"amount": {"type": "number"}},
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "ok"}},
                }
            },
            "/v1/legacy": {
                "get": {"summary": "旧接口", "responses": {"200": {"description": "ok"}}}
            },
        },
    }
    res1 = m3_client.post("/api/ci/specs/sync", json={"sourceLabel": "v1", "document": spec_v1})
    assert res1.status_code == 200, res1.text
    assert "diffSummary" not in res1.json()

    # Generate cases for both endpoints
    eps = [ep for ep in m3_client.get("/api/endpoints").json()["items"] if ep["path"].startswith("/v1/")]
    assert len(eps) == 2
    assert m3_client.post(
        "/api/cases/generate",
        json={"endpointIds": [ep["id"] for ep in eps], "categories": ["正向场景"]},
    ).status_code == 200

    # Upload v2: /v1/legacy removed, /v1/invoices adds required `currency`, /v1/health added
    spec_v2 = {
        "openapi": "3.0.3",
        "info": {"title": "Billing API", "version": "2.0"},
        "paths": {
            "/v1/invoices": {
                "post": {
                    "summary": "创建账单",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["amount", "currency"],
                                    "properties": {
                                        "amount": {"type": "number"},
                                        "currency": {"type": "string", "example": "CNY"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"201": {"description": "created"}},
                }
            },
            "/v1/health": {
                "get": {"summary": "健康检查", "responses": {"200": {"description": "ok"}}}
            },
        },
    }
    res2 = m3_client.post("/api/ci/specs/sync", json={"sourceLabel": "v2", "document": spec_v2})
    assert res2.status_code == 200, res2.text
    summary = res2.json()["diffSummary"]
    assert summary["addedCount"] == 1
    assert summary["removedCount"] == 1
    assert summary["changedCount"] == 1
    assert summary["breakingCount"] == 2
    assert summary["impactedCaseCount"] == 2

    diffs = m3_client.get("/api/specs/diffs").json()["items"]
    assert len(diffs) == 1
    detail = m3_client.get(f"/api/specs/diffs/{diffs[0]['id']}").json()
    assert detail["diff"]["added"][0]["path"] == "/v1/health"
    assert detail["diff"]["removed"][0]["path"] == "/v1/legacy"
    assert detail["diff"]["changed"][0]["breaking"] is True
    assert len(detail["impactedCases"]) == 2


def test_failure_diagnosis_and_self_healing_apply_verify_loop(m3_client):
    assert m3_client.put(
        "/api/environments/test",
        json={"name": "测试环境", "baseUrl": "https://billing.internal", "authType": "none"},
    ).status_code == 200

    # Sync spec with required body field `currency` and documented 201 response
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Heal Service", "version": "1.0"},
        "paths": {
            "/heal/orders": {
                "post": {
                    "summary": "下单",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["skuId", "currency"],
                                    "properties": {
                                        "skuId": {"type": "integer", "example": 1001},
                                        "currency": {"type": "string", "example": "CNY"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"200": {"description": "ok"}, "201": {"description": "created"}},
                }
            },
            "/heal/crash": {
                "get": {"summary": "崩溃接口", "responses": {"200": {"description": "ok"}}}
            },
        },
    }
    assert m3_client.post("/api/ci/specs/sync", json={"sourceLabel": "heal", "document": spec}).status_code == 200
    eps = {ep["path"]: ep for ep in m3_client.get("/api/endpoints").json()["items"] if ep["path"].startswith("/heal/")}
    assert m3_client.post(
        "/api/cases/generate",
        json={"endpointIds": [eps["/heal/orders"]["id"], eps["/heal/crash"]["id"]], "categories": ["正向场景"]},
    ).status_code == 200

    cases = {c["path"]: c for c in m3_client.get("/api/cases").json()["items"] if c["path"].startswith("/heal/")}
    order_case = cases["/heal/orders"]
    crash_case = cases["/heal/crash"]

    # Make order_case stale: drop `currency` from body & set expectedStatus=200
    assert m3_client.patch(
        f"/api/cases/{order_case['id']}",
        json={"body": {"skuId": 1001}, "expectedStatus": 200},
    ).status_code == 200

    # Insert a failed run with both a stale_case (422 missing currency) and a service_bug (500)
    run_id = uuid.uuid4().hex[:12]
    results = [
        {
            "id": order_case["id"],
            "name": order_case["name"],
            "outcome": "failed",
            "method": "POST",
            "path": "/heal/orders",
            "expectedStatus": 200,
            "actualStatus": 422,
            "missingFields": ["currency"],
            "message": "HTTP 422，缺少必填字段 currency",
        },
        {
            "id": crash_case["id"],
            "name": crash_case["name"],
            "outcome": "failed",
            "method": "GET",
            "path": "/heal/crash",
            "expectedStatus": 200,
            "actualStatus": 500,
            "message": "HTTP 500 Internal Server Error",
        },
    ]
    with main.db() as conn:
        conn.execute(
            """INSERT INTO runs
               (id, project_id, status, case_total, pass_count, fail_count, environment_name, started_at, finished_at, results_json, name, kind)
               VALUES (?, 'default', 'failed', 2, 0, 2, '测试环境', ?, ?, ?, '诊断测试', 'cases')""",
            (run_id, main.now(), main.now(), json.dumps(results, ensure_ascii=False)),
        )

    diag = m3_client.post(f"/api/runs/{run_id}/diagnose")
    assert diag.status_code == 200, diag.text
    proposals = {p["caseId"]: p for p in diag.json()["items"]}
    assert len(proposals) == 2

    # 500 error MUST be classified as service_bug with empty patch (never hide bugs!)
    bug_prop = proposals[crash_case["id"]]
    assert bug_prop["classification"] == "service_bug"
    assert bug_prop["patch"] == {}

    # 422 missing currency MUST be classified as stale_case with concrete body patch
    stale_prop = proposals[order_case["id"]]
    assert stale_prop["classification"] == "stale_case"
    assert stale_prop["patch"]["body"]["currency"] == "CNY"
    assert stale_prop["status"] == "pending"

    # Apply patch & trigger verification run (queued in external worker mode)
    applied = m3_client.post(
        f"/api/healing/proposals/{stale_prop['id']}/apply",
        json={"runVerification": True},
    )
    assert applied.status_code == 200, applied.text
    applied_body = applied.json()
    assert applied_body["case"]["body"]["currency"] == "CNY"
    assert applied_body["proposal"]["status"] == "applied"
    verify_run_id = applied_body["verificationRun"]["id"]
    assert verify_run_id

    # Mark verification run as passed -> listing proposals auto-transitions to `verified`
    with main.db() as conn:
        conn.execute(
            "UPDATE runs SET status='passed', pass_count=1, fail_count=0, finished_at=? WHERE id=?",
            (main.now(), verify_run_id),
        )
    refreshed = {p["id"]: p for p in m3_client.get(f"/api/healing/proposals?runId={run_id}").json()["items"]}
    assert refreshed[stale_prop["id"]]["status"] == "verified"

    # Rejecting bug proposal marks it rejected
    rej = m3_client.post(f"/api/healing/proposals/{bug_prop['id']}/reject")
    assert rej.status_code == 200
    assert rej.json()["status"] == "rejected"

"""Tests for case quality review, coverage gap scanning, failure clustering, and execution receipts."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.services.quality import (
    audit_cases_quality,
    build_run_receipt,
    cluster_run_failures,
    scan_coverage_gaps,
    score_candidate_case,
)
from backend.services.usage import record_llm_usage


@pytest.fixture
def quality_client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "quality.sqlite3")
    main.init_db()
    return TestClient(main.app)


def test_audit_cases_quality_catches_all_five_issues():
    ep = {
        "id": "ep-1",
        "method": "DELETE",
        "path": "/api/admin/coupons/{coupon_id}",
        "params": [{"name": "coupon_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
        "responses": {
            "200": {
                "description": "OK",
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "code": {"type": "integer", "const": 0},
                                "data": {"type": "object", "properties": {"city": {"type": "string"}}},
                            },
                        }
                    }
                },
            }
        },
    }
    cases = [
        # 1. Zero business assertion (warn -> needs_fix, unverified)
        {
            "id": "c-unverified", "endpointId": "ep-1", "name": "删除优惠券正向",
            "method": "DELETE", "path": "/api/admin/coupons/{coupon_id}",
            "pathValues": {"coupon_id": "1"}, "expectedStatus": 200, "assertions": [],
        },
        # 2. Non-integer 400 test still passing integer `1` (error -> invalid)
        {
            "id": "c-bad-path", "endpointId": "ep-1", "name": "删除优惠券_优惠券ID非整数_返回 400",
            "method": "DELETE", "path": "/api/admin/coupons/{coupon_id}",
            "pathValues": {"coupon_id": "1"}, "expectedStatus": 400,
            "assertions": [{"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 10001}],
        },
        # 3. authOverride=none misused on expired-token case (error -> invalid)
        {
            "id": "c-bad-auth", "endpointId": "ep-1", "name": "删除优惠券_accessToken已过期_返回 401",
            "method": "DELETE", "path": "/api/admin/coupons/{coupon_id}",
            "pathValues": {"coupon_id": "1"}, "expectedStatus": 401, "authOverride": "none",
            "assertions": [{"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 10012}],
        },
        # 4. Root $.city instead of $.data.city (error -> invalid)
        {
            "id": "c-wrapper", "endpointId": "ep-1", "name": "断言包裹错误",
            "method": "DELETE", "path": "/api/admin/coupons/{coupon_id}",
            "pathValues": {"coupon_id": "2"}, "expectedStatus": 200,
            "assertions": [{"type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京"}],
        },
        # 5. Duplicate of c-unverified
        {
            "id": "c-dup", "endpointId": "ep-1", "name": "删除优惠券正向副本",
            "method": "DELETE", "path": "/api/admin/coupons/{coupon_id}",
            "pathValues": {"coupon_id": "1"}, "expectedStatus": 200, "assertions": [],
        },
    ]

    report = audit_cases_quality(cases, {"ep-1": ep})
    assert report["summary"]["total"] == 5
    assert report["summary"]["invalid"] == 3
    assert report["summary"]["unverified"] == 2

    by_id = {item["caseId"]: item for item in report["items"]}
    assert any(i["code"] == "missing_business_assertion" for i in by_id["c-unverified"]["issues"])
    assert any(i["code"] == "invalid_negative_path_value" for i in by_id["c-bad-path"]["issues"])
    assert any(i["code"] == "auth_override_misuse" for i in by_id["c-bad-auth"]["issues"])
    assert any(i["code"] == "root_jsonpath_mismatch" for i in by_id["c-wrapper"]["issues"])
    assert any(i["code"] == "duplicate_case" for i in by_id["c-dup"]["issues"])


def test_coverage_gap_scan_and_failure_clusters_and_receipt():
    eps = [
        {
            "id": "ep-a", "specId": 2, "method": "POST", "path": "/api/orders", "summary": "创建订单", "tags": ["订单"],
            "responses": {
                "201": {"description": "Created"},
                "400": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 400 | 10001 | 参数校验失败 | 参数错误 | errors |"},
                "409": {"description": "| HTTP | code | 触发条件 | 提示示例 | data |\n|---|---|---|---|---|\n| 409 | 30002 | 库存不足 | 库存不足 | null |"},
            },
        },
        {
            "id": "ep-b", "specId": 2, "method": "GET", "path": "/api/coupons", "summary": "优惠券列表", "tags": ["优惠券"],
            "responses": {"200": {"description": "OK"}},
        },
    ]
    cases = [
        {
            "id": "c-1", "endpointId": "ep-a", "method": "POST", "path": "/api/orders", "category": "参数校验",
            "expectedStatus": 400, "assertions": [{"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 10001}],
        }
    ]
    gap = scan_coverage_gaps(eps, cases, spec_types={2: "url"})
    assert gap["summary"]["totalEndpoints"] == 2
    assert gap["summary"]["coveredEndpoints"] == 1
    assert gap["summary"]["uncoveredCount"] == 1
    assert gap["uncoveredEndpoints"][0]["endpointId"] == "ep-b"
    assert gap["summary"]["documentedErrorCodes"] == 2
    assert gap["summary"]["coveredErrorCodes"] == 1
    assert gap["missingErrorCodes"][0]["code"] == 30002

    # Failure clustering groups repeated auth failures & wrapper mismatches
    results = [
        {"name": "用例1", "outcome": "failed", "expectedStatus": 400, "actualStatus": 403, "actualBusinessCode": 10021},
        {"name": "用例2", "outcome": "failed", "expectedStatus": 200, "actualStatus": 403, "actualBusinessCode": 10021},
        {"name": "用例3", "outcome": "failed", "expectedStatus": 200, "actualStatus": 200,
         "assertionResults": [{"type": "jsonpath", "target": "$.city", "operator": "eq", "passed": False, "message": "JSONPath 目标路径不存在"}]},
        {"name": "用例4", "outcome": "passed", "expectedStatus": 200, "actualStatus": 200},
    ]
    clusters = cluster_run_failures(results)
    assert clusters[0]["kind"] == "auth_error" and clusters[0]["count"] == 2
    assert clusters[1]["kind"] == "assertion_path" and clusters[1]["count"] == 1

    receipt = build_run_receipt(results, case_total=4)
    assert receipt["passed"] == 1
    assert receipt["unverified"] == 1
    assert receipt["verifiedPassed"] == 0
    assert receipt["failed"] == 3
    assert receipt["effectivePassRate"] == 0.0


def test_quality_tools_via_http_api(quality_client):
    res_review = quality_client.post("/api/agent/tools/case_review/invoke", json={"arguments": {}})
    assert res_review.status_code == 200, res_review.text
    assert "summary" in res_review.json()["result"]

    res_gap = quality_client.post("/api/agent/tools/coverage_gap_scan/invoke", json={"arguments": {}})
    assert res_gap.status_code == 200, res_gap.text
    assert "coverageRate" in res_gap.json()["result"]["summary"]


def test_score_candidate_case_gate():
    ep = {
        "id": "ep-1", "method": "POST", "path": "/api/user/addresses",
        "responses": {
            "201": {
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "code": {"type": "integer"},
                                "data": {"type": "object", "properties": {"city": {"type": "string"}}},
                            },
                        }
                    }
                }
            }
        },
    }
    weak = {"id": "c-weak", "endpointId": "ep-1", "name": "新增地址", "method": "POST", "path": "/api/user/addresses", "expectedStatus": 201, "assertions": []}
    s_weak = score_candidate_case(weak, ep)
    assert s_weak["score"] == 0.60
    assert s_weak["accepted"] is False

    strong = {
        "id": "c-strong", "endpointId": "ep-1", "name": "新增地址", "method": "POST", "path": "/api/user/addresses",
        "expectedStatus": 201,
        "assertions": [
            {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 0},
            {"type": "jsonpath", "target": "$.data.city", "operator": "eq", "expected": "北京"},
        ],
    }
    s_strong = score_candidate_case(strong, ep)
    assert s_strong["score"] >= 0.90
    assert s_strong["accepted"] is True

    bad_wrapper = {
        "id": "c-wrap", "endpointId": "ep-1", "name": "新增地址", "method": "POST", "path": "/api/user/addresses",
        "expectedStatus": 201,
        "assertions": [
            {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 0},
            {"type": "jsonpath", "target": "$.city", "operator": "eq", "expected": "北京"},
        ],
    }
    s_wrap = score_candidate_case(bad_wrapper, ep)
    assert s_wrap["accepted"] is False
    assert s_wrap["score"] < s_strong["score"]


def test_prod_env_guard_blocks_teardown_recipe(quality_client):
    env_res = quality_client.post("/api/environments", json={
        "name": "生产环境",
        "baseUrl": "https://prod.example.com",
        "envTier": "prod",
        "auth": {"type": "none"},
    })
    assert env_res.status_code == 200, env_res.text
    assert env_res.json()["envTier"] == "prod"
    env_id = env_res.json()["id"]

    rec_res = quality_client.post("/api/recipes", json={
        "name": "清理生产数据",
        "kind": "teardown",
        "steps": [{"name": "删除", "method": "DELETE", "path": "/api/items/1", "expectedStatus": 200}],
    })
    assert rec_res.status_code == 200, rec_res.text
    rec_id = rec_res.json()["id"]

    blocked = quality_client.post(f"/api/recipes/{rec_id}/test", json={"environmentId": env_id})
    assert blocked.status_code == 403, blocked.text
    assert "生产" in blocked.json()["detail"] or "prod" in blocked.json()["detail"].lower()


def test_llm_usage_ledger_and_analytics_api(quality_client):
    record_llm_usage(project_id="default", model="gpt-4o-mini", stage="agent_chat", prompt_chars=400, completion_chars=200, latency_ms=320, ok=True)
    record_llm_usage(project_id="default", model="gpt-4o-mini", stage="case_gen", prompt_chars=800, completion_chars=400, latency_ms=640, ok=False)

    api_res = quality_client.get("/api/analytics/llm-usage")
    assert api_res.status_code == 200, api_res.text
    data = api_res.json()
    assert data["totalCalls"] == 2
    assert data["successCalls"] == 1
    assert data["estTotalTokens"] == 450
    assert data["avgLatencyMs"] == 480
    assert "agent_chat" in data["byStage"]
    assert "gpt-4o-mini" in data["byModel"]

    tool_res = quality_client.post("/api/agent/tools/llm_usage_summary/invoke", json={"arguments": {}})
    assert tool_res.status_code == 200
    assert tool_res.json()["result"]["totalCalls"] == 2

    score_res = quality_client.post("/api/agent/tools/candidate_score/invoke", json={
        "arguments": {
            "candidate": {"name": "弱用例", "method": "GET", "path": "/api/ping", "expectedStatus": 200, "assertions": []},
        }
    })
    assert score_res.status_code == 200, score_res.text
    assert score_res.json()["result"]["accepted"] is False

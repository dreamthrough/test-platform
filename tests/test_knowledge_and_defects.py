"""Tests for chunked project knowledge search and defect tracking closed-loop."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.services.knowledge import chunk_markdown


@pytest.fixture
def kd_client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "kd.sqlite3")
    main.init_db()
    return TestClient(main.app)


def test_chunk_markdown_heading_aware():
    doc = (
        "# 订单模块\n\n"
        "待支付订单允许用户主动取消，取消后自动释放库存。\n\n"
        "# 优惠券模块\n\n"
        "仅 ADMIN 与 STAFF 角色可以删除未发行的优惠券草稿，普通用户返回 403/10021。"
    )
    chunks = chunk_markdown(doc, max_chars=200)
    assert len(chunks) == 2
    assert chunks[0]["heading"] == "订单模块"
    assert chunks[1]["heading"] == "优惠券模块"


def test_project_doc_chunk_search_and_tool(kd_client):
    prd = (
        "# 订单取消规则\n\n"
        "待支付状态允许取消；已发货订单不可直接取消，需要走退款售后流程。\n\n"
        "# 优惠券权限\n\n"
        "删除优惠券草稿仅限 STAFF/ADMIN，无权限时返回 HTTP 403 与业务码 10021。"
    )
    created = kd_client.post("/api/project-docs", json={
        "title": "商城业务规则 PRD",
        "docType": "prd",
        "content": prd,
    })
    assert created.status_code == 200, created.text
    doc_id = created.json()["id"]

    res = kd_client.get("/api/project-docs/search", params={"q": "优惠券草稿 10021"})
    assert res.status_code == 200, res.text
    hits = res.json()["items"]
    assert len(hits) >= 1
    assert hits[0]["heading"] == "优惠券权限"
    assert "403" in hits[0]["snippet"]

    tool_res = kd_client.post(
        "/api/agent/tools/project_doc_search/invoke",
        json={"arguments": {"query": "待支付 取消", "limit": 3}},
    )
    assert tool_res.status_code == 200
    assert tool_res.json()["result"]["items"][0]["heading"] == "订单取消规则"

    assert kd_client.delete(f"/api/project-docs/{doc_id}").status_code == 200
    after_del = kd_client.get("/api/project-docs/search", params={"q": "优惠券草稿"}).json()
    assert after_del["count"] == 0


def test_defects_crud_and_from_run_redaction(kd_client):
    # Seed a failed run containing a sensitive token in request headers / response body
    with main.db() as conn:
        results = [{
            "id": "case-9",
            "name": "创建订单_库存不足",
            "method": "POST",
            "path": "/api/orders",
            "expectedStatus": 409,
            "actualStatus": 500,
            "outcome": "failed",
            "message": "期望 409，实际 500 服务器内部错误",
            "requestDetails": {"headers": {"Authorization": "Bearer super-secret-jwt-999"}},
            "responsePreview": {"code": 10051, "accessToken": "leak-tok-abc"},
            "assertionResults": [{"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 30002, "actual": 10051, "passed": False}],
        }]
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('run-bug-001', '下单回归', 'cases', 'failed', 1, 0, 1, '测试环境', '2026-12-28T00:00:00+00:00', ?)""",
            (json.dumps(results, ensure_ascii=False),),
        )

    created = kd_client.post("/api/defects/from-run", json={
        "runId": "run-bug-001",
        "caseId": "case-9",
        "severity": "critical",
    })
    assert created.status_code == 200, created.text
    defect = created.json()
    assert defect["status"] == "open"
    assert defect["severity"] == "critical"
    assert defect["runId"] == "run-bug-001"
    # Secrets must be redacted in stored defect evidence
    dumped = json.dumps(defect["evidence"], ensure_ascii=False)
    assert "super-secret-jwt-999" not in dumped
    assert "leak-tok-abc" not in dumped

    updated = kd_client.patch(f"/api/defects/{defect['id']}", json={"status": "resolved", "verificationRunId": "run-verify-002"})
    assert updated.status_code == 200
    assert updated.json()["status"] == "resolved"
    assert updated.json()["verificationRunId"] == "run-verify-002"

    listed = kd_client.get("/api/defects")
    assert listed.status_code == 200
    assert listed.json()["summary"]["total"] == 1
    assert listed.json()["summary"]["byStatus"]["resolved"] == 1

    # Agent tool defect_create requires confirmation
    blocked = kd_client.post("/api/agent/tools/defect_create/invoke", json={"arguments": {"title": "测试缺陷"}})
    assert blocked.status_code == 409

    ok_tool = kd_client.post(
        "/api/agent/tools/defect_create/invoke",
        json={"confirm": True, "arguments": {"title": "Agent提单", "severity": "major"}},
    )
    assert ok_tool.status_code == 200
    assert ok_tool.json()["result"]["title"] == "Agent提单"

    assert kd_client.delete(f"/api/defects/{defect['id']}").status_code == 200

    ov = kd_client.get("/api/analytics/overview")
    assert ov.status_code == 200, ov.text
    snap = ov.json()
    assert set(snap.keys()) >= {"defects", "knowledge", "llmUsage", "jobs"}

    # Queue monitoring + recover expired leases + cancel queued job
    with main.db() as conn:
        conn.execute(
            """INSERT INTO runs (id, name, kind, status, case_total, pass_count, fail_count, environment_name, started_at, results_json)
               VALUES ('run-q-001', '排队任务', 'cases', 'queued', 1, 0, 0, '测试环境', '2026-12-28T00:00:00+00:00', '[]')"""
        )
        conn.execute(
            """INSERT INTO job_queue (id, project_id, environment_id, run_id, status, created_at)
               VALUES ('job-q-001', 'default', 'test', 'run-q-001', 'queued', '2026-12-28T00:00:00+00:00')"""
        )
    q = kd_client.get("/api/runs/queue")
    assert q.status_code == 200
    assert q.json()["queuedCount"] == 1
    assert q.json()["items"][0]["runId"] == "run-q-001"

    rec = kd_client.post("/api/runs/queue/recover")
    assert rec.status_code == 200
    assert rec.json()["recovered"] == 0

    cancelled = kd_client.post("/api/runs/run-q-001/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

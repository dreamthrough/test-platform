from __future__ import annotations

import json
import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.project_memory import database_project_memory


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "m13-test-master-secret-key")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "m13.sqlite3")
    main.init_db()
    with TestClient(main.app) as test_client:
        yield test_client


def test_encrypted_environment_secrets_and_concurrent_multi_env_runs(client, monkeypatch):
    # Configure active 'test' environment and a second non-active 'staging' environment with server-hosted secrets.
    assert client.put(
        "/api/environments/test",
        json={
            "name": "测试环境",
            "baseUrl": "https://test.svc.internal",
            "authType": "bearer",
            "authSecrets": {"token": "test-super-secret-token"},
            "variables": [{"name": "api_secret", "secret": True}],
            "secretVariables": {"api_secret": "test-var-secret-123"},
            "timeoutSec": 15,
        },
    ).status_code == 200

    staging_resp = client.post(
        "/api/environments",
        json={
            "name": "预发环境",
            "baseUrl": "https://staging.svc.internal",
            "authType": "bearer",
            "authSecrets": {"token": "staging-super-secret-token"},
            "variables": [{"name": "api_secret", "secret": True}],
            "secretVariables": {"api_secret": "staging-var-secret-999"},
            "timeoutSec": 25,
        },
    )
    assert staging_resp.status_code == 200, staging_resp.text
    staging = staging_resp.json()
    assert staging["isActive"] is False
    assert staging["configuredAuthKeys"] == ["token"]
    assert staging["timeoutSec"] == 25
    assert staging["variables"] == [{"name": "api_secret", "secret": True, "hasSecret": True}]

    # Plaintext secrets must NEVER appear in API responses or database dump.
    all_envs = json.dumps(client.get("/api/environments").json())
    for secret in ("test-super-secret-token", "staging-super-secret-token", "test-var-secret-123", "staging-var-secret-999"):
        assert secret not in all_envs
    with main.db() as conn:
        dump = "".join(conn.iterdump())
        for secret in ("test-super-secret-token", "staging-super-secret-token", "test-var-secret-123", "staging-var-secret-999"):
            assert secret not in dump
        assert "enc:v1:" in dump

    # Generate a simple GET case (not bound to any specific env).
    endpoints = client.get("/api/endpoints").json()["items"]
    get_ep = next(ep for ep in endpoints if ep["method"] == "GET")
    assert client.post("/api/cases/generate", json={"endpointIds": [get_ep["id"]], "categories": ["正向场景"]}).status_code == 200
    case_id = client.get("/api/cases").json()["items"][0]["id"]

    dispatched: list[dict] = []
    monkeypatch.setattr(main, "run_pytest", lambda run_id, env_payload, cases: dispatched.append({"run_id": run_id, "env": env_payload}))

    # Run against non-active staging AND active test with ZERO browser credentials sent -> both succeed with server-hosted secrets!
    r_staging = client.post("/api/runs", json={"environmentId": staging["id"], "caseIds": [case_id]})
    assert r_staging.status_code == 200, r_staging.text
    r_test = client.post("/api/runs", json={"environmentId": "test", "caseIds": [case_id]})
    assert r_test.status_code == 200, r_test.text

    assert len(dispatched) == 2
    assert dispatched[0]["env"]["base_url"] == "https://staging.svc.internal"
    assert dispatched[0]["env"]["auth"]["token"] == "staging-super-secret-token"
    assert dispatched[0]["env"]["variables"]["api_secret"] == "staging-var-secret-999"
    assert dispatched[0]["env"]["timeout"] == 25
    assert dispatched[1]["env"]["base_url"] == "https://test.svc.internal"
    assert dispatched[1]["env"]["auth"]["token"] == "test-super-secret-token"
    assert dispatched[1]["env"]["variables"]["api_secret"] == "test-var-secret-123"
    assert dispatched[1]["env"]["timeout"] == 15

    # Agent task can also plan & approve against non-active staging while 'test' remains active!
    chat = client.post("/api/ai/chat", json={"goal": "运行查询商品列表用例"}).json()
    task_id = chat["taskId"]
    planned = client.post(f"/api/agent/tasks/{task_id}/plan", json={"version": 0, "environmentId": staging["id"], "caseId": case_id})
    assert planned.status_code == 200, planned.text
    assert planned.json()["plan"]["environmentId"] == staging["id"]

    # Modifying target staging env URL invalidates the plan (409 stale) even though active env did not change.
    assert client.put(
        f"/api/environments/{staging['id']}",
        json={"name": "预发环境", "baseUrl": "https://staging-v2.svc.internal", "authType": "bearer"},
    ).status_code == 200
    stale = client.post(f"/api/agent/tasks/{task_id}/approve", json={"version": 1})
    assert stale.status_code == 409


def test_server_side_ai_providers_encrypt_keys_and_power_chat_and_generation(client, monkeypatch):
    created = client.post(
        "/api/ai/providers",
        json={
            "name": "团队默认模型",
            "scope": "project",
            "baseUrl": "https://llm.corp.internal/v1",
            "model": "deepseek-chat",
            "apiKey": "sk-team-secret-api-key-98765",
            "isDefault": True,
        },
    )
    assert created.status_code == 200, created.text
    provider = created.json()
    assert provider["hasApiKey"] is True
    assert "sk-team-secret-api-key-98765" not in json.dumps(client.get("/api/ai/providers").json())
    with main.db() as conn:
        assert "sk-team-secret-api-key-98765" not in "".join(conn.iterdump())

    seen_keys: list[str] = []

    def fake_complete(conn_cfg, prompt, *, test=False):
        seen_keys.append(conn_cfg.apiKey.get_secret_value())
        return json.dumps({"type": "reply", "text": "已通过服务端托管模型回答。"})

    monkeypatch.setattr(main, "complete", fake_complete)

    # Chat works WITHOUT passing `llm` from browser!
    reply = client.post("/api/ai/chat", json={"goal": "介绍一下当前项目"})
    assert reply.status_code == 200, reply.text
    assert reply.json()["answer"] == "已通过服务端托管模型回答。"
    assert seen_keys == ["sk-team-secret-api-key-98765"]


def test_server_side_spec_rules_conversations_and_db_memory(client):
    # Spec rules persist in DB
    initial = client.get("/api/spec-rules").json()
    assert len(initial["rules"]) >= 5
    updated_rules = [*initial["rules"], ["安全头校验", "响应包含 X-Content-Type-Options", "建议"]]
    saved = client.put("/api/spec-rules", json={"rules": updated_rules, "sections": initial["sections"]})
    assert saved.status_code == 200
    assert len(client.get("/api/spec-rules").json()["rules"]) == len(updated_rules)

    # Agent conversation persists in DB
    assert client.get("/api/agent/conversation").json()["turns"] == []
    turn = {"id": "t1", "prompt": "查一下状态", "answer": "当前正常"}
    assert client.put("/api/agent/conversation", json={"turns": [turn]}).status_code == 200
    assert client.get("/api/agent/conversation").json()["turns"] == [turn]
    assert client.delete("/api/agent/conversation").status_code == 200
    assert client.get("/api/agent/conversation").json()["turns"] == []

    # Portable DatabaseMemoryStore (used on PostgreSQL) remember/search/forget
    mem = database_project_memory(main.db)
    assert "已记住" in mem.remember("project:default", "报告先列失败原因，再列复测建议")
    assert "可能包含凭据" in mem.remember("project:default", "密码是 super-secret")
    found = mem.search("project:default", "报告格式")
    assert len(found) == 1 and "失败原因" in found[0]["text"]
    assert "已删除" in mem.forget("project:default", found[0]["id"], "失败原因")
    assert mem.search("project:default", "报告") == []

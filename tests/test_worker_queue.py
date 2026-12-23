from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.services.queue import claim_next_job, recover_expired_leases
from backend.worker import process_one_job


@pytest.fixture()
def external_client(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKER_MODE", "external")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "worker-queue-test-secret-key")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "queue.sqlite3")
    main.init_db()
    with TestClient(main.app) as client:
        yield client


def _setup_case_and_env(client: TestClient) -> tuple[str, str]:
    assert client.put(
        "/api/environments/test",
        json={
            "name": "测试环境",
            "baseUrl": "https://test.worker.internal",
            "authType": "bearer",
            "authSecrets": {"token": "worker-secret-bearer-token"},
        },
    ).status_code == 200
    endpoints = client.get("/api/endpoints").json()["items"]
    get_ep = next(ep for ep in endpoints if ep["method"] == "GET")
    assert client.post("/api/cases/generate", json={"endpointIds": [get_ep["id"]], "categories": ["正向场景"]}).status_code == 200
    case_id = client.get("/api/cases").json()["items"][0]["id"]
    return "test", case_id


def test_external_worker_enqueues_encrypted_job_executes_and_scrubs_payload(external_client, monkeypatch):
    env_id, case_id = _setup_case_and_env(external_client)
    executed: list[tuple[str, dict]] = []

    def fake_run(run_id, env_payload, cases):
        executed.append((run_id, env_payload))
        with main.db() as conn:
            conn.execute(
                "UPDATE runs SET status='passed', pass_count=1, fail_count=0, finished_at=? WHERE id=?",
                (main.now(), run_id),
            )

    monkeypatch.setattr(main, "run_pytest", fake_run)

    created = external_client.post("/api/runs", json={"environmentId": env_id, "caseIds": [case_id]})
    assert created.status_code == 200, created.text
    run_id = created.json()["id"]

    # In external mode, API must NOT execute inline.
    assert executed == []
    status = external_client.get("/api/runs/queue").json()
    assert status["workerMode"] == "external"
    assert status["queuedCount"] == 1

    # Queued payload in DB must be encrypted (zero plaintext secret leakage).
    with main.db() as conn:
        dump = "".join(conn.iterdump())
        assert "worker-secret-bearer-token" not in dump
        assert "enc:v1:" in dump

    # Worker claims, decrypts, executes, and scrubs payload ciphertext immediately on completion.
    assert process_one_job("worker-unit-1") is True
    assert len(executed) == 1
    assert executed[0][0] == run_id
    assert executed[0][1]["auth"]["token"] == "worker-secret-bearer-token"
    assert process_one_job("worker-unit-1") is False

    with main.db() as conn:
        job = conn.execute("SELECT status, payload_ciphertext FROM job_queue WHERE run_id=?", (run_id,)).fetchone()
        assert job["status"] == "done"
        assert job["payload_ciphertext"] is None


def test_queue_per_env_concurrency_limit_and_cancel_queued_run(external_client):
    env_id, case_id = _setup_case_and_env(external_client)
    first = external_client.post("/api/runs", json={"environmentId": env_id, "caseIds": [case_id]}).json()
    second = external_client.post("/api/runs", json={"environmentId": env_id, "caseIds": [case_id]}).json()

    # Claim first job with per-env limit = 1 -> second job must stay queued until first completes.
    with main.db() as conn:
        claimed_1 = claim_next_job(conn, "worker-a", max_per_env=1)
        assert claimed_1 and claimed_1["runId"] == first["id"]
        claimed_2 = claim_next_job(conn, "worker-b", max_per_env=1)
        assert claimed_2 is None

    # Running job cannot be cancelled via queue cancel endpoint (409).
    assert external_client.post(f"/api/runs/{first['id']}/cancel").status_code == 409

    # Queued second job CAN be cancelled safely and its payload is scrubbed.
    cancelled = external_client.post(f"/api/runs/{second['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    with main.db() as conn:
        job2 = conn.execute("SELECT status, payload_ciphertext FROM job_queue WHERE run_id=?", (second["id"],)).fetchone()
        assert job2["status"] == "cancelled"
        assert job2["payload_ciphertext"] is None


def test_expired_worker_lease_recovers_as_interrupted_without_replaying(external_client, monkeypatch):
    env_id, case_id = _setup_case_and_env(external_client)
    monkeypatch.setattr(main, "run_pytest", lambda *_: pytest.fail("must not auto-replay crashed worker"))

    chat = external_client.post("/api/ai/chat", json={"goal": "运行查询商品列表用例"}).json()
    task_id = chat["taskId"]
    assert external_client.post(f"/api/agent/tasks/{task_id}/plan", json={"version": 0, "environmentId": env_id, "caseId": case_id}).status_code == 200
    approved = external_client.post(f"/api/agent/tasks/{task_id}/approve", json={"version": 1}).json()
    run_id = approved["runId"]

    # Simulate worker claiming job and crashing (lease already in the past).
    with main.db() as conn:
        claimed = claim_next_job(conn, "crashed-worker", lease_seconds=60)
        assert claimed and claimed["runId"] == run_id
        conn.execute("UPDATE job_queue SET lease_expires_at='2020-01-01T00:00:00+00:00' WHERE id=?", (claimed["id"],))

    with main.db() as conn:
        recovered = recover_expired_leases(conn)
        assert recovered == 1
        job = conn.execute("SELECT status, payload_ciphertext FROM job_queue WHERE run_id=?", (run_id,)).fetchone()
        assert job["status"] == "interrupted"
        assert job["payload_ciphertext"] is None

    detail = external_client.get(f"/api/agent/tasks/{task_id}").json()
    assert detail["state"] == "interrupted"
    assert "未自动重试" in detail["events"][-1]["message"]
    run = external_client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "error"
    with main.db() as conn:
        run_err = conn.execute("SELECT error FROM runs WHERE id=?", (run_id,)).fetchone()["error"]
        assert "未自动重试" in (run_err or "")

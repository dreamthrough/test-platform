from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.scheduler import tick_scheduler
from backend.services import notifier
from backend.services.cron import cron_matches, next_fire_time, parse_cron


@pytest.fixture()
def plan_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "false")
    monkeypatch.setenv("WORKER_MODE", "external")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "m2-plans-ci-test-secret-key")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "m2.sqlite3")
    main.init_db()
    with TestClient(main.app) as client:
        yield client


def _seed_env_and_cases(client: TestClient) -> tuple[str, list[str]]:
    resp = client.put(
        "/api/environments/test",
        json={
            "name": "测试环境",
            "baseUrl": "https://api.example.internal",
            "authType": "none",
        },
    )
    assert resp.status_code == 200, resp.text
    endpoints = client.get("/api/endpoints").json()["items"]
    get_eps = [ep for ep in endpoints if ep["method"] == "GET"][:2]
    assert get_eps
    gen = client.post(
        "/api/cases/generate",
        json={"endpointIds": [ep["id"] for ep in get_eps], "categories": ["正向场景"]},
    )
    assert gen.status_code == 200, gen.text
    cases = client.get("/api/cases").json()["items"]
    return "test", [c["id"] for c in cases[:2]]


def test_cron_parser_matching_and_next_fire():
    parse_cron("*/15 9-18 * * 1-5")
    # 2026-06-01 is Monday. 01:00 UTC == 09:00 Asia/Shanghai
    dt_utc = datetime(2026, 6, 1, 1, 0, tzinfo=timezone.utc)
    assert cron_matches("0 9 * * 1-5", dt_utc, "Asia/Shanghai") is True
    assert cron_matches("0 10 * * 1-5", dt_utc, "Asia/Shanghai") is False
    # Sunday 09:00 Asia/Shanghai (2026-05-31 01:00 UTC) matches weekday 0 or 7
    sun_utc = datetime(2026, 5, 31, 1, 0, tzinfo=timezone.utc)
    assert cron_matches("0 9 * * 0", sun_utc, "Asia/Shanghai") is True
    assert cron_matches("0 9 * * 7", sun_utc, "Asia/Shanghai") is True
    assert cron_matches("0 9 * * 1-5", sun_utc, "Asia/Shanghai") is False

    nxt = next_fire_time("30 9 * * *", "Asia/Shanghai", after=dt_utc)
    assert nxt == "2026-06-01T01:30:00+00:00"

    with pytest.raises(ValueError):
        parse_cron("0 9 * *")
    with pytest.raises(ValueError):
        parse_cron("61 * * * *")


def test_plan_crud_encrypts_webhook_and_never_leaks_plaintext(plan_client):
    env_id, case_ids = _seed_env_and_cases(plan_client)
    secret_hook = "https://open.feishu.cn/open-apis/bot/v2/hook/super-secret-hook-999"

    created = plan_client.post(
        "/api/plans",
        json={
            "name": "每日核心回归",
            "description": "每天早 9 点巡检",
            "environmentId": env_id,
            "targetType": "cases",
            "targetIds": case_ids,
            "cronExpr": "0 9 * * 1-5",
            "timezone": "Asia/Shanghai",
            "enabled": True,
            "concurrencyPolicy": "skip",
            "passRateThreshold": 90,
            "notifyChannel": "feishu",
            "notifyOn": "failure",
            "notifyWebhookUrl": secret_hook,
        },
    )
    assert created.status_code == 200, created.text
    plan = created.json()
    assert plan["hasWebhook"] is True
    assert plan["passRateThreshold"] == 90
    assert plan["nextRunAt"] is not None
    assert secret_hook not in created.text

    # Verify DB stores ciphertext only, never plaintext webhook URL.
    with main.db() as conn:
        dump = "".join(conn.iterdump())
        assert secret_hook not in dump
        assert "enc:v1:" in dump

    # Updating without notifyWebhookUrl preserves existing encrypted webhook.
    updated = plan_client.put(
        f"/api/plans/{plan['id']}",
        json={
            "name": "每日核心回归 V2",
            "environmentId": env_id,
            "targetType": "cases",
            "targetIds": case_ids,
            "cronExpr": "0 9 * * 1-5",
            "timezone": "Asia/Shanghai",
            "enabled": True,
            "concurrencyPolicy": "skip",
            "passRateThreshold": 95,
            "notifyChannel": "feishu",
            "notifyOn": "always",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["hasWebhook"] is True
    assert updated.json()["passRateThreshold"] == 95

    # Clearing webhook removes it.
    cleared = plan_client.put(
        f"/api/plans/{plan['id']}",
        json={
            "name": "每日核心回归 V2",
            "environmentId": env_id,
            "targetType": "cases",
            "targetIds": case_ids,
            "enabled": True,
            "notifyChannel": "none",
            "clearWebhook": True,
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["hasWebhook"] is False

    # Invalid cron rejected with 400.
    bad = plan_client.post(
        "/api/plans",
        json={
            "name": "Bad Cron",
            "environmentId": env_id,
            "targetType": "cases",
            "targetIds": case_ids,
            "cronExpr": "not-a-cron",
        },
    )
    assert bad.status_code == 400


def test_cron_scheduler_idempotency_and_concurrency_skip(plan_client):
    env_id, case_ids = _seed_env_and_cases(plan_client)
    created = plan_client.post(
        "/api/plans",
        json={
            "name": "每分钟巡检",
            "environmentId": env_id,
            "targetType": "cases",
            "targetIds": case_ids,
            "cronExpr": "* * * * *",
            "timezone": "Asia/Shanghai",
            "enabled": True,
            "concurrencyPolicy": "skip",
        },
    )
    assert created.status_code == 200
    plan_id = created.json()["id"]

    t1 = datetime(2026, 6, 1, 1, 0, 10, tzinfo=timezone.utc)
    first_tick = tick_scheduler(t1)
    assert len(first_tick) == 1
    assert first_tick[0]["status"] == "triggered"
    assert first_tick[0]["deduplicated"] is False
    run_id = first_tick[0]["runId"]
    assert run_id is not None

    # Second tick in the exact same minute must deduplicate and NOT create another run.
    second_tick = tick_scheduler(datetime(2026, 6, 1, 1, 0, 45, tzinfo=timezone.utc))
    assert len(second_tick) == 1
    assert second_tick[0]["deduplicated"] is True
    assert second_tick[0]["runId"] == run_id

    # Next minute while previous run is still 'queued' -> concurrency_policy='skip' records a skipped trigger.
    t2 = datetime(2026, 6, 1, 1, 1, 5, tzinfo=timezone.utc)
    third_tick = tick_scheduler(t2)
    assert len(third_tick) == 1
    assert third_tick[0]["status"] == "skipped"
    assert third_tick[0]["runId"] is None

    history = plan_client.get(f"/api/plans/{plan_id}/triggers").json()["items"]
    assert len(history) == 2
    assert {item["status"] for item in history} == {"triggered", "skipped"}


def test_ci_trigger_gate_spec_sync_and_token_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("WORKER_MODE", "external")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "m2-ci-auth-secret-key")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "ci.sqlite3")
    main.init_db()

    with TestClient(main.app) as client:
        setup = client.post(
            "/api/auth/setup",
            json={"username": "admin", "password": "Password123!", "displayName": "Admin"},
        )
        assert setup.status_code == 200, setup.text

        # Configure default project environment, case, and plan.
        env_id, case_ids = _seed_env_and_cases(client)
        plan = client.post(
            "/api/plans",
            json={
                "name": "发布前 CI 门禁",
                "environmentId": env_id,
                "targetType": "cases",
                "targetIds": case_ids,
                "passRateThreshold": 80,
            },
        ).json()

        # Issue a CI API token for default project.
        token_resp = client.post(
            "/api/projects/default/tokens",
            json={"name": "gitlab-ci", "scopes": ["read", "run", "write"]},
        )
        assert token_resp.status_code == 200, token_resp.text
        pat = token_resp.json()["token"]

        # Create a second project to verify token cross-project isolation.
        proj2 = client.post("/api/projects", json={"name": "Payment", "slug": "payment"}).json()

    # Use a fresh unauthenticated TestClient simulating a CI runner with Bearer PAT only.
    with TestClient(main.app) as ci_client:
        headers = {"Authorization": f"Bearer {pat}", "X-Project-Id": "default"}

        # Cross-project call with default project's PAT must be forbidden.
        forbidden = ci_client.post(
            f"/api/ci/plans/{plan['id']}/trigger",
            headers={"Authorization": f"Bearer {pat}", "X-Project-Id": proj2["id"]},
            json={},
        )
        assert forbidden.status_code == 403

        # Trigger via CI API with idempotency key.
        trig1 = ci_client.post(
            f"/api/ci/plans/{plan['id']}/trigger",
            headers=headers,
            json={
                "idempotencyKey": "pipeline-42",
                "gitBranch": "release/v2",
                "commitSha": "abcdef1234567",
            },
        )
        assert trig1.status_code == 200, trig1.text
        data1 = trig1.json()
        assert data1["deduplicated"] is False
        run_id = data1["runId"]
        assert data1["statusUrl"] == f"/api/ci/runs/{run_id}"

        # Retrying same idempotency key returns same runId without creating duplicate run.
        trig2 = ci_client.post(
            f"/api/ci/plans/{plan['id']}/trigger",
            headers=headers,
            json={"idempotencyKey": "pipeline-42"},
        )
        assert trig2.status_code == 200
        assert trig2.json()["deduplicated"] is True
        assert trig2.json()["runId"] == run_id

        # Simulate run completion with 1/2 passed (50% < 80% threshold -> gatePassed=False).
        with main.db() as conn:
            conn.execute(
                """UPDATE runs
                   SET status='failed', case_total=2, pass_count=1, fail_count=1, finished_at=?, results_json=?
                   WHERE id=?""",
                (
                    main.now(),
                    json.dumps(
                        [
                            {"name": "用例1", "outcome": "passed", "method": "GET", "path": "/ok"},
                            {"name": "用例2", "outcome": "failed", "method": "GET", "path": "/bad", "message": "HTTP 500"},
                        ],
                        ensure_ascii=False,
                    ),
                    run_id,
                ),
            )

        status_fail = ci_client.get(f"/api/ci/runs/{run_id}", headers=headers)
        assert status_fail.status_code == 200
        body_fail = status_fail.json()
        assert body_fail["finished"] is True
        assert body_fail["passRate"] == 50.0
        assert body_fail["gateThreshold"] == 80
        assert body_fail["gatePassed"] is False
        assert body_fail["firstFailure"]["name"] == "用例2"

        # Threshold query override (50%) passes the gate.
        status_override = ci_client.get(f"/api/ci/runs/{run_id}?threshold=50", headers=headers)
        assert status_override.json()["gatePassed"] is True

        # CI OpenAPI spec sync pushes YAML spec cleanly.
        openapi_yaml = """
openapi: 3.0.3
info:
  title: CI Synced Order API
  version: "1.0"
paths:
  /v2/orders:
    get:
      summary: 查询订单
      responses:
        "200":
          description: ok
"""
        sync_resp = ci_client.post(
            "/api/ci/specs/sync",
            headers=headers,
            json={"sourceLabel": "GitLab CI", "content": openapi_yaml},
        )
        assert sync_resp.status_code == 200, sync_resp.text
        assert sync_resp.json()["title"] == "CI Synced Order API"
        assert sync_resp.json()["endpointCount"] == 1


def test_webhook_notifications_respect_notify_on_and_channel_formats(plan_client, monkeypatch):
    env_id, case_ids = _seed_env_and_cases(plan_client)
    sent: list[tuple[str, dict]] = []

    class FakeResponse:
        is_success = True
        status_code = 200

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            sent.append((url, json))
            return FakeResponse()

    monkeypatch.setattr(notifier.httpx, "Client", FakeClient)

    plan = plan_client.post(
        "/api/plans",
        json={
            "name": "企微失败告警计划",
            "environmentId": env_id,
            "targetType": "cases",
            "targetIds": case_ids,
            "passRateThreshold": 100,
            "notifyChannel": "wecom",
            "notifyOn": "failure",
            "notifyWebhookUrl": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo-key",
        },
    ).json()

    # Manual test-notify works and formats WeCom markdown payload.
    test_resp = plan_client.post(f"/api/plans/{plan['id']}/test-notify", json={})
    assert test_resp.status_code == 200
    assert len(sent) == 1
    assert sent[0][1]["msg_type"] == "markdown"
    assert "企微失败告警计划" in sent[0][1]["markdown"]["content"]

    # Trigger run 1 -> finishes passed (100% >= 100%) -> notify_on='failure' should NOT alert.
    r1 = plan_client.post(f"/api/plans/{plan['id']}/trigger", json={}).json()["runId"]
    with main.db() as conn:
        conn.execute(
            "UPDATE runs SET status='passed', case_total=1, pass_count=1, fail_count=0, finished_at=? WHERE id=?",
            (main.now(), r1),
        )
    notifier.notify_for_completed_run(r1)
    assert len(sent) == 1  # No new notification

    # Trigger run 2 -> finishes failed -> notify_on='failure' MUST alert once and mark notified_at.
    r2 = plan_client.post(f"/api/plans/{plan['id']}/trigger", json={}).json()["runId"]
    with main.db() as conn:
        conn.execute(
            "UPDATE runs SET status='failed', case_total=2, pass_count=1, fail_count=1, finished_at=?, results_json=? WHERE id=?",
            (
                main.now(),
                json.dumps([{"name": "下单接口", "outcome": "failed", "message": "库存不足"}], ensure_ascii=False),
                r2,
            ),
        )
    notifier.notify_for_completed_run(r2)
    assert len(sent) == 2
    assert "未通过" in sent[1][1]["markdown"]["content"]
    assert "下单接口：库存不足" in sent[1][1]["markdown"]["content"]

    # Calling notify again for same run_id must be a no-op (notified_at already recorded).
    notifier.notify_for_completed_run(r2)
    assert len(sent) == 2

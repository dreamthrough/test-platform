from __future__ import annotations

import json
import pytest
from fastapi.testclient import TestClient

from backend import main


@pytest.fixture()
def secured_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("PLATFORM_SECRET_KEY", "test-platform-secret-key-for-m12")
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "secured.sqlite3")
    main.init_db()
    with TestClient(main.app) as client:
        yield client


def test_auth_required_blocks_unauthenticated_and_allows_bootstrap(secured_client):
    assert secured_client.get("/api/health").status_code == 200
    status = secured_client.get("/api/auth/status").json()
    assert status["authRequired"] is True
    assert status["needsSetup"] is True
    assert status["authenticated"] is False

    # Protected routes must reject unauthenticated callers with 401.
    for path in ("/api/overview", "/api/cases", "/api/environments", "/api/agent/tasks"):
        assert secured_client.get(path).status_code == 401

    # Initial admin bootstrap works once and sets session cookie.
    setup = secured_client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "Password123!", "displayName": "平台管理员", "email": "admin@corp.test"},
    )
    assert setup.status_code == 200, setup.text
    assert setup.json()["user"]["role"] == "admin"
    assert secured_client.get("/api/overview").status_code == 200

    # Non-localhost Host header works once authenticated (localhost hard-lock removed).
    remote = secured_client.post(
        "/api/ai/intent",
        json={"goal": "查询当前用例数量"},
        headers={"Host": "qa-platform.internal.company.com"},
    )
    assert remote.status_code == 200, remote.text
    assert remote.json()["intent"] == "query"

    # Second setup must be rejected.
    second = secured_client.post("/api/auth/setup", json={"username": "admin2", "password": "Password123!"})
    assert second.status_code == 409

    # Logout clears session.
    assert secured_client.post("/api/auth/logout").status_code == 200
    assert secured_client.get("/api/overview").status_code == 401


def test_rbac_and_multi_project_isolation(secured_client):
    # Setup admin
    admin_login = secured_client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "Password123!"},
    ).json()
    admin_headers = {"Authorization": f"Bearer {admin_login['accessToken']}"}

    # Create Project B
    proj_b = secured_client.post(
        "/api/projects",
        json={"name": "支付中心", "slug": "payment-core", "description": "支付接口测试"},
        headers=admin_headers,
    )
    assert proj_b.status_code == 200, proj_b.text
    proj_b_id = proj_b.json()["id"]

    # Create QA and Viewer accounts
    qa_user = secured_client.post(
        "/api/users",
        json={"username": "qa_alice", "password": "Password123!", "displayName": "Alice"},
        headers=admin_headers,
    ).json()
    viewer_user = secured_client.post(
        "/api/users",
        json={"username": "viewer_bob", "password": "Password123!", "displayName": "Bob"},
        headers=admin_headers,
    ).json()

    # Assign roles ONLY in Project B
    assert secured_client.post(
        f"/api/projects/{proj_b_id}/members",
        json={"userId": qa_user["id"], "role": "qa"},
        headers=admin_headers,
    ).status_code == 200
    assert secured_client.post(
        f"/api/projects/{proj_b_id}/members",
        json={"userId": viewer_user["id"], "role": "viewer"},
        headers=admin_headers,
    ).status_code == 200

    # Use fresh clients without shared cookies for separate user sessions
    with TestClient(main.app) as qa_client, TestClient(main.app) as viewer_client:
        qa_token = qa_client.post("/api/auth/login", json={"username": "qa_alice", "password": "Password123!"}).json()["accessToken"]
        viewer_token = viewer_client.post("/api/auth/login", json={"username": "viewer_bob", "password": "Password123!"}).json()["accessToken"]
        qa_headers_b = {"Authorization": f"Bearer {qa_token}", "X-Project-Id": proj_b_id}
        qa_headers_default = {"Authorization": f"Bearer {qa_token}", "X-Project-Id": "default"}
        viewer_headers_b = {"Authorization": f"Bearer {viewer_token}", "X-Project-Id": proj_b_id}

        # Neither QA nor Viewer may access default project
        assert qa_client.get("/api/overview", headers=qa_headers_default).status_code == 403
        assert viewer_client.get("/api/overview", headers={"Authorization": f"Bearer {viewer_token}", "X-Project-Id": "default"}).status_code == 403

        # Project B starts clean (0 specs/endpoints, isolated from default sample spec)
        assert qa_client.get("/api/overview", headers=qa_headers_b).json()["specCount"] == 0
        assert secured_client.get("/api/overview", headers={**admin_headers, "X-Project-Id": "default"}).json()["specCount"] == 1

        # Viewer can read Project B, cannot mutate
        assert viewer_client.get("/api/overview", headers=viewer_headers_b).status_code == 200
        assert viewer_client.post(
            "/api/environments",
            json={"name": "预发", "baseUrl": "https://pay.staging.test", "authType": "bearer"},
            headers=viewer_headers_b,
        ).status_code == 403

        # QA cannot create platform users
        assert qa_client.post(
            "/api/users",
            json={"username": "rogue", "password": "Password123!"},
            headers=qa_headers_b,
        ).status_code == 403

        # QA can import spec, generate cases, and create environment in Project B
        spec_doc = {
            "openapi": "3.0.3",
            "info": {"title": "支付服务 API", "version": "1.0.0"},
            "paths": {
                "/api/payments": {
                    "get": {"summary": "查询支付流水", "responses": {"200": {"description": "OK"}}}
                }
            },
        }
        imported = qa_client.post(
            "/api/specs/import-file",
            files={"file": ("payment.json", json.dumps(spec_doc).encode("utf-8"), "application/json")},
            headers=qa_headers_b,
        )
        assert imported.status_code == 200, imported.text
        endpoints_b = qa_client.get("/api/endpoints", headers=qa_headers_b).json()["items"]
        assert len(endpoints_b) == 1
        assert endpoints_b[0]["path"] == "/api/payments"

        # Default project does NOT see Project B's endpoints
        endpoints_default = secured_client.get("/api/endpoints", headers={**admin_headers, "X-Project-Id": "default"}).json()["items"]
        assert all(ep["path"] != "/api/payments" for ep in endpoints_default)


def test_ci_api_token_scoping_and_revocation(secured_client):
    admin_login = secured_client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "Password123!"},
    ).json()
    admin_headers = {"Authorization": f"Bearer {admin_login['accessToken']}"}

    proj_b = secured_client.post(
        "/api/projects",
        json={"name": "订单中心", "slug": "orders-ci"},
        headers=admin_headers,
    ).json()
    proj_b_id = proj_b["id"]

    # Create CI token with read+run scopes for Project B
    token_resp = secured_client.post(
        f"/api/projects/{proj_b_id}/tokens",
        json={"name": "GitLab CI Runner", "scopes": ["read", "run"], "expiresInDays": 30},
        headers=admin_headers,
    )
    assert token_resp.status_code == 200, token_resp.text
    token_data = token_resp.json()
    raw_token = token_data["token"]
    assert raw_token.startswith("pat_")

    # Plaintext token must not be stored in DB
    with main.db() as conn:
        assert raw_token not in "".join(conn.iterdump())

    with TestClient(main.app) as ci_client:
        ci_headers = {"Authorization": f"Bearer {raw_token}"}
        # Automatically scoped to Project B without needing X-Project-Id
        ov = ci_client.get("/api/overview", headers=ci_headers)
        assert ov.status_code == 200
        assert ov.json()["specCount"] == 0

        # Cannot escape Project B by passing X-Project-Id: default
        escaped = ci_client.get("/api/overview", headers={**ci_headers, "X-Project-Id": "default"})
        assert escaped.status_code == 403

        # Cannot perform write actions without write scope
        write_attempt = ci_client.post(
            "/api/environments",
            json={"name": "CI 注入环境", "baseUrl": "https://ci.test"},
            headers=ci_headers,
        )
        assert write_attempt.status_code == 403

        # Revoke token -> immediately 401
        revoked = secured_client.delete(
            f"/api/projects/{proj_b_id}/tokens/{token_data['id']}",
            headers=admin_headers,
        )
        assert revoked.status_code == 200
        assert ci_client.get("/api/overview", headers=ci_headers).status_code == 401


def test_project_portfolio_business_lines_color_env_templates_and_archive(secured_client):
    setup = secured_client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "Password123!", "displayName": "Admin"},
    )
    assert setup.status_code == 200, setup.text
    admin_headers: dict[str, str] = {}

    created = secured_client.post(
        "/api/projects",
        json={
            "name": "电商交易线",
            "slug": "ecommerce-trade",
            "businessLine": "核心电商",
            "color": "#0f8f8e",
            "description": "订单与支付核心链路",
            "seedEnvironments": True,
        },
        headers=admin_headers,
    )
    assert created.status_code == 200, created.text
    proj = created.json()
    assert proj["businessLine"] == "核心电商"
    assert proj["color"] == "#0f8f8e"
    assert proj["archivedAt"] is None

    # 3 default environments seeded (开发环境, 测试环境 [active], 预发环境)
    envs = secured_client.get(
        "/api/environments",
        headers={**admin_headers, "X-Project-Id": proj["id"]},
    ).json()["items"]
    assert {e["name"] for e in envs} == {"开发环境", "测试环境", "预发环境"}
    assert sum(1 for e in envs if e["isActive"]) == 1

    # Portfolio overview returns KPIs for both default and new business line project
    overview = secured_client.get("/api/projects/overview", headers=admin_headers)
    assert overview.status_code == 200, overview.text
    by_id = {item["id"]: item for item in overview.json()["items"]}
    assert "default" in by_id and proj["id"] in by_id
    assert by_id[proj["id"]]["businessLine"] == "核心电商"
    assert by_id[proj["id"]]["stats"]["envCount"] == 3
    assert by_id["default"]["stats"]["endpointCount"] > 0

    # Update color, business line, and archive / restore
    archived = secured_client.patch(
        f"/api/projects/{proj['id']}",
        json={"businessLine": "大零售电商", "color": "#7c3aed", "archived": True},
        headers=admin_headers,
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["businessLine"] == "大零售电商"
    assert archived.json()["color"] == "#7c3aed"
    assert archived.json()["archivedAt"] is not None

    # Default project cannot be archived
    bad_archive = secured_client.patch(
        "/api/projects/default",
        json={"archived": True},
        headers=admin_headers,
    )
    assert bad_archive.status_code == 400

    # Restore archived project
    restored = secured_client.patch(
        f"/api/projects/{proj['id']}",
        json={"archived": False},
        headers=admin_headers,
    )
    assert restored.status_code == 200
    assert restored.json()["archivedAt"] is None

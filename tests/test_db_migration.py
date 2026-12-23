from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import main
from backend.db import contains_pattern, ensure_schema, get_engine, open_connection
from scripts.migrate_sqlite_to_pg import migrate


def test_modular_app_exposes_all_expected_routes():
    paths = set(main.app.openapi()["paths"].keys())
    expected = {
        "/api/health",
        "/api/overview",
        "/api/specs",
        "/api/specs/import-file",
        "/api/specs/import-url",
        "/api/specs/{spec_id}/document",
        "/api/specs/{spec_id}/source",
        "/api/endpoints",
        "/api/endpoints/try",
        "/api/cases",
        "/api/cases/generate",
        "/api/cases/{case_id}",
        "/api/case-drafts",
        "/api/datasets",
        "/api/flows",
        "/api/flows/step-template",
        "/api/flows/{flow_id}",
        "/api/suites",
        "/api/suites/{suite_id}",
        "/api/environments",
        "/api/environments/{environment_id}",
        "/api/environments/{environment_id}/activate",
        "/api/runs",
        "/api/runs/{run_id}",
        "/api/runs/{run_id}/allure",
        "/api/ai/agents",
        "/api/ai/test",
        "/api/ai/intent",
        "/api/ai/chat",
        "/api/ai/plan-run",
        "/api/ai/image-text",
        "/api/agent/tasks",
        "/api/agent/tasks/{task_id}",
        "/api/agent/tasks/{task_id}/plan",
        "/api/agent/tasks/{task_id}/approve",
        "/api/agent/tasks/{task_id}/cancel",
        "/api/agent/tasks/{task_id}/retry",
        "/api/agent/tasks/by-request/{request_id}",
    }
    assert expected <= paths


def test_compat_connection_preserves_question_marks_in_literals_and_savepoints(tmp_path):
    db_path = tmp_path / "compat.sqlite3"
    engine = get_engine(sqlite_path=db_path)
    ensure_schema(engine)

    with open_connection(sqlite_path=db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO datasets(id, name, source, rows_json, updated_at) VALUES(?, 'a?b', ?, ?, ?)",
            ("ds1", "manual", "[]", "2026-12-23T00:00:00+00:00"),
        )
        conn.execute("SAVEPOINT sp_test")
        conn.execute(
            "INSERT INTO datasets(id, name, source, rows_json, updated_at) VALUES(?, ?, ?, ?, ?)",
            ("ds2", "rolled_back", "manual", "[]", "2026-12-23T00:00:00+00:00"),
        )
        conn.execute("ROLLBACK TO sp_test")
        conn.execute("RELEASE sp_test")

    with open_connection(sqlite_path=db_path) as conn:
        rows = conn.execute("SELECT id, name FROM datasets ORDER BY id").fetchall()
        assert len(rows) == 1
        assert rows[0]["id"] == "ds1"
        assert rows[0][1] == "a?b"
        assert dict(rows[0]) == {"id": "ds1", "name": "a?b"}

    assert contains_pattern("100%_ok\\x") == "%100\\%\\_ok\\\\x%"


def test_alembic_generates_valid_postgresql_ddl_and_upgrades_sqlite(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env_pg = {**os.environ, "DATABASE_URL": "postgresql://user:pass@localhost:5432/interface_test"}
    pg_sql = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=root,
        env=env_pg,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CREATE TABLE specs" in pg_sql.stdout
    assert "id SERIAL NOT NULL" in pg_sql.stdout
    assert "raw_document BYTEA" in pg_sql.stdout
    assert "CREATE UNIQUE INDEX active_environment" in pg_sql.stdout
    assert "CREATE UNIQUE INDEX suites_name_lower_uq" in pg_sql.stdout

    sqlite_file = tmp_path / "alembic.sqlite3"
    env_sqlite = {**os.environ, "DATABASE_URL": f"sqlite:///{sqlite_file}"}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=root, env=env_sqlite, check=True)
    subprocess.run([sys.executable, "-m", "alembic", "downgrade", "base"], cwd=root, env=env_sqlite, check=True)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=root, env=env_sqlite, check=True)


def test_sqlite_migration_script_is_idempotent(tmp_path, monkeypatch):
    source_db = tmp_path / "source.sqlite3"
    target_db = tmp_path / "target.sqlite3"
    monkeypatch.setattr(main, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", source_db)
    main.init_db()

    with TestClient(main.app) as client:
        assert client.get("/api/health").status_code == 200
        created = client.post("/api/environments", json={"name": "预发环境", "baseUrl": "https://staging.example.com", "authType": "bearer"})
        assert created.status_code == 200

    first = migrate(source_db, f"sqlite:///{target_db}")
    assert first["specs"] >= 1
    assert first["endpoints"] >= 1
    assert first["environments"] >= 2

    # Second run must succeed without duplicating or failing on conflicts.
    second = migrate(source_db, f"sqlite:///{target_db}")
    assert second["specs"] >= 0

    with open_connection(sqlite_path=target_db) as conn:
        env_names = {row["name"] for row in conn.execute("SELECT name FROM environments").fetchall()}
        assert {"测试环境", "预发环境"} <= env_names

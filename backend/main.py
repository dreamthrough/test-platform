"""FastAPI application entrypoint, database wiring, and router assembly."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import agent_tasks as tasks
from .ai_connection import complete, router as ai_router
from .config import load_settings
from .db import ensure_schema, get_engine, open_connection
from .environment_login import login_for_token
from .project_agent import ProjectData
from .project_memory import project_memory_for
from .pytest_harness.diagnostics import response_diagnostics
from .pytest_harness.test_generated import flow_step_auth

SETTINGS = load_settings()
ROOT = SETTINGS.root_dir
LOCAL_DIR = SETTINGS.data_dir
DB_PATH = SETTINGS.default_sqlite_path
MAX_INTERACTIVE_RESPONSE_BYTES = 2 * 1024 * 1024
CREATE_TESTCASE_PROMPT = Path(__file__).with_name("prompts") / "create_testcase.md"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def current_database_url() -> str | None:
    configured = (os.environ.get("DATABASE_URL") or "").strip()
    if configured and DB_PATH == SETTINGS.default_sqlite_path:
        return configured
    return None


def db():
    url = current_database_url()
    if not url:
        LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    return open_connection(database_url=url, sqlite_path=None if url else DB_PATH)


@asynccontextmanager
async def lifespan(_app):
    with db() as conn:
        tasks.recover_interrupted(conn, finalize_case_drafts, LOCAL_DIR)
    if not current_database_url():
        project_memory_for(LOCAL_DIR / "langmem.sqlite3")
    yield


app = FastAPI(title="接口测试 Agent", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=SETTINGS.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(ai_router)


@app.exception_handler(RequestValidationError)
async def input_validation_error(request: Request, error: RequestValidationError):
    if request.url.path.startswith("/api/agent/tasks") or request.url.path in {
        "/api/ai/test",
        "/api/ai/image-text",
        "/api/ai/chat",
        "/api/ai/intent",
        "/api/ai/plan-run",
        "/api/cases/generate",
        "/api/cases/generate/stream",
    }:
        return JSONResponse(status_code=422, content={"detail": "请求字段格式错误，请检查接入配置和生成选项"})
    return await request_validation_exception_handler(request, error)


# Domain services and routers are registered after core runtime bindings so
# test monkeypatches on backend.main propagate transparently.
from .services.allure import (  # noqa: E402
    ALLURE_BACKFILL_LOCK,
    ALLURE_REPORT_DIR_NAME,
    ALLURE_REPORT_TIMEOUT,
    ALLURE_RESULTS_DIR_NAME,
    HARNESS_DIR,
    allure_command,
    allure_report_dir,
    allure_report_info,
    allure_report_url,
    allure_results_dir,
    backfill_allure_report,
    generate_allure_report,
    maybe_backfill_allure,
    run_pytest,
    set_allure_status,
)
from .services.execution import (  # noqa: E402
    attach_run_definitions,
    case_run_name,
    login_endpoint_for_run,
    request_contract,
    run_summary_wire,
    run_wire,
)
from .services.openapi import (  # noqa: E402
    MAX_SPEC_BYTES,
    build_cases,
    canonical_json,
    case_for,
    decode_endpoint,
    deduplicate_endpoints,
    infer_document_format,
    parse_document,
    persist_endpoints,
    positive_status,
    resolve_schema,
    response_business_codes,
    sanitize,
    security_schemes_from_document,
    seed_sample_spec,
)
from .routers import agent as agent_router  # noqa: E402
from .routers import auth as auth_router  # noqa: E402
from .routers import cases as cases_router  # noqa: E402
from .routers import ci as ci_router  # noqa: E402
from .routers import defects as defects_router  # noqa: E402
from .routers import docs as docs_router  # noqa: E402
from .routers import environments as environments_router  # noqa: E402
from .routers import flows as flows_router  # noqa: E402
from .routers import healing as healing_router  # noqa: E402
from .routers import plans as plans_router  # noqa: E402
from .routers import projects as projects_router  # noqa: E402
from .routers import providers as providers_router  # noqa: E402
from .routers import recipes as recipes_router  # noqa: E402
from .routers import runs as runs_router  # noqa: E402
from .routers import specs as specs_router  # noqa: E402
from .routers import tools as tools_router  # noqa: E402
from .routers import ui_automation as ui_automation_router  # noqa: E402
from .routers import workspace_state as workspace_state_router  # noqa: E402
from .routers.agent import execute_agent_task, finalize_case_drafts, promote_passed_case_drafts  # noqa: E402
from .security import ensure_bootstrap_data  # noqa: E402


def init_db() -> None:
    url = current_database_url()
    if not url:
        LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    engine = get_engine(database_url=url, sqlite_path=None if url else DB_PATH)
    ensure_schema(engine)
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        ensure_bootstrap_data(connection)
        connection.execute(
            """UPDATE cases SET updated_at = (
                SELECT MAX(flows.updated_at) FROM flows WHERE flows.case_id = cases.id
            ) WHERE method = 'FLOW' AND updated_at IS NULL"""
        )
        connection.execute(
            """INSERT INTO environments(id,project_id,name,base_url,auth_type,updated_at)
            VALUES('test', 'default', '测试环境', '', 'bearer', ?)
            ON CONFLICT (id) DO NOTHING""",
            (now(),),
        )
        connection.execute(
            """UPDATE environments SET is_active=1,updated_at=?
            WHERE id='test' AND project_id='default' AND NOT EXISTS (SELECT 1 FROM environments WHERE project_id='default' AND is_active=1)""",
            (now(),),
        )
        count = connection.execute("SELECT COUNT(*) FROM specs WHERE project_id='default'").fetchone()[0]
        if count == 0:
            seed_sample_spec(connection, project_id="default")
        for spec in connection.execute("SELECT * FROM specs").fetchall():
            try:
                document = json.loads(spec["raw_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(document, dict) and isinstance(document.get("paths"), dict):
                raw_document = spec["raw_document"]
                if raw_document is None:
                    raw_document = spec["raw_json"].encode("utf-8")
                elif isinstance(raw_document, memoryview):
                    raw_document = raw_document.tobytes()
                connection.execute(
                    """UPDATE specs SET raw_document=?, source_format=?, content_sha256=?, content_size=?
                    WHERE id=?""",
                    (
                        raw_document,
                        spec["source_format"] or infer_document_format(raw_document),
                        spec["content_sha256"] or hashlib.sha256(raw_document).hexdigest(),
                        len(raw_document),
                        spec["id"],
                    ),
                )
                persist_endpoints(connection, spec["id"], document)
        deduplicate_endpoints(connection)


app.include_router(auth_router.router)
app.include_router(projects_router.router)
app.include_router(providers_router.router)
app.include_router(workspace_state_router.router)
app.include_router(specs_router.router)
app.include_router(docs_router.router)
app.include_router(defects_router.router)
app.include_router(environments_router.router)
app.include_router(cases_router.router)
app.include_router(flows_router.router)
app.include_router(recipes_router.router)
app.include_router(runs_router.router)
app.include_router(healing_router.router)
app.include_router(plans_router.router)
app.include_router(ci_router.router)
app.include_router(agent_router.router)
app.include_router(tools_router.router)
app.include_router(ui_automation_router.router)

init_db()

frontend_dir = ROOT / "dist"
if (frontend_dir / "index.html").is_file():
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="workbench")

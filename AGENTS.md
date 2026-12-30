# AGENTS.md

Repository guide for AI coding agents working in **API Test Agent** (`test-platform`).

## Project Overview

AI-driven OpenAPI / Swagger API testing workbench with:
- **Frontend**: React 19 + TypeScript + Vite 6 (`src/`), built into `dist/` and served by FastAPI.
- **Backend**: FastAPI + SQLAlchemy / Alembic + SQLite (local) or PostgreSQL (team Docker Compose) (`backend/`).
- **Execution Engine**: Dynamic `pytest` harness (`backend/pytest_harness/`) with JSONPath / Header / Latency / JSON Schema assertions and Allure HTML reports.
- **Agent & Memory**: Project-scoped API & UI test agents (`backend/project_agent.py`, `backend/services/api_agent_graph.py`, `backend/services/ui_graph.py`) orchestrated with **LangGraph `StateGraph`** and **LangMem** memory (`backend/project_memory.py`, `scope="project:<id>"` for API vs `scope="ui:<id>"` for UI).

## Key Directories

- `backend/main.py` — FastAPI app entrypoint, lifespan hooks, router assembly.
- `backend/routers/` — HTTP & streaming endpoints (`specs`, `cases`, `flows`, `recipes`, `runs`, `environments`, `plans`, `agent`, `tools`, `ui_automation`, `docs`, `defects`, `workspace_state`, `projects`, `ci`, etc.).
- `backend/services/` — Domain logic (`openapi`, `dependencies`, `execution`, `allure`, `spec_diff`, `healing`, `secrets`, `plans`, `notifier`, `quality`, `usage`, `knowledge`, `ui_runner`, `ui_graph`, `api_agent_graph`, `triage_graph`, `case_gen_graph`, `release_gate_graph`, `supervisor_graph`, `guardrails`).
- `backend/db/` — SQLAlchemy models (`models.py`), connection/schema helpers (`engine.py`), and Alembic migrations (`migrations/versions/`).
- `backend/prompts/` — Runtime system prompts for test case generation (`create_testcase.md`), the API test agent (`project_agent.md`), and the isolated Playwright UI agent (`ui_agent.md`).
- `backend/pytest_harness/` — `pytest` runner, assertion engine, variable substitution, and redacted diagnostics.
- `backend/agent_tools/` — Unified Agent Tool Registry (`registry.py`, `core_tools.py`, `domain_tools.py`) registering 36 tools with Pydantic schemas, risk tiers (`read`/`write`/`execute`/`destructive`), confirmation guards, RBAC, and recursive redaction; exports `generic` / `openai` / `anthropic` / `mcp` schemas.
- `backend/mcp_server.py` — Zero-dependency MCP JSON-RPC 2.0 server over stdio (`python -m backend.mcp_server --project default [--allow-write] [--allow-execute] [--auto-confirm]`).
- `skills/` — 8 reusable `SKILL.md` workflow SOPs (`failure-triage-and-heal`, `case-design-with-rules`, `case-quality-and-coverage`, `document-import-and-knowledge`, `openapi-onboarding`, `flow-and-fixture-builder`, `release-regression-gate`, `ui-automation-playwright`).
- `src/` — React pages & components (`InterfacesPage`, `CasesPage`, `FlowsPage`, `DatasetsPage`, `EnvironmentPage`, `UiAutomationPage`, `AgentWorkbench`, `RunReportDialog`, `WorkspaceModals`).
- `tests/` — `pytest` test suite (`tests/test_agent_tools.py` covers registry exports, confirmation guards, tool loop, offline fix proposals, Phase 3 tools, and MCP handlers).

## Core Commands

### Frontend
```bash
npm install
npm run build        # runs `tsc -b && vite build`
npm run dev          # Vite dev server on http://localhost:5173
```

### Backend (macOS / Linux)
```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn backend.main:app --reload
```

### Backend (Windows PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### Migrations & Tests
```bash
DATABASE_URL=sqlite:///./migration_check.sqlite3 .venv/bin/python -m alembic upgrade head
.venv/bin/python -m pytest -q
```
Always invoke pytest via `python -m pytest` so the repository root is on `sys.path`.

## Conventions & Guardrails

1. **Database schema changes**: Update `backend/db/models.py`, the SQLite migration fallback in `backend/db/engine.py`, **and** add a new Alembic revision in `backend/db/migrations/versions/` so both local SQLite and Docker/PostgreSQL stay in sync.
2. **Security & redaction**: Never echo or commit plaintext passwords, Bearer tokens, API keys, webhook URLs, `.env`, `.local/`, `*.sqlite3`, or `*.key` / `*.pem` files. All environment secrets must go through `backend/services/secrets.py`; all report/memory/agent payloads must remain redacted.
3. **Assertions schema**: Canonical assertion JSONPath key is `target` (backward-compatible with `path` on input in `backend/pytest_harness/assertions.py`).
4. **Cross-platform compatibility**: Avoid hardcoding POSIX-only paths in Python backend code. Check `allure` and `allure.cmd` for Allure CLI resolution. Local Vision OCR (`backend/agent_images.py`) is macOS-only and must degrade cleanly with HTTP `501` elsewhere.
5. **Prompt files**: Changes to `backend/prompts/create_testcase.md` and `backend/prompts/project_agent.md` take effect on the next request without restarting the server.
6. **Before pushing**: Verify `npm run build`, `alembic upgrade head` on a fresh SQLite DB, and `python -m pytest -q`.

"""Playwright UI Automation API router: pages, elements, cases, AI generation, and execution runs."""
from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..project_memory import contains_private_value
from ..runtime import rt
from ..security import AuthContext, require_project
from ..services.ui_runner import (
    check_playwright_runtime,
    execute_ui_case,
    explore_ui_page,
    generate_ui_steps_from_goal,
    plan_ui_steps_with_llm,
)
from .providers import resolve_ai_connection

router = APIRouter()


def _parse_json(raw: Any, fallback: Any):
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw or json.dumps(fallback))
    except (TypeError, json.JSONDecodeError):
        return fallback


def _page_wire(r) -> dict[str, Any]:
    return {
        "id": r["id"],
        "projectId": r["project_id"],
        "name": r["name"],
        "urlPath": r["url_path"] or "/",
        "description": r["description"] or "",
        "createdAt": r["created_at"],
        "updatedAt": r["updated_at"],
    }


def _elem_wire(r) -> dict[str, Any]:
    return {
        "id": r["id"],
        "projectId": r["project_id"],
        "pageId": r["page_id"],
        "name": r["name"],
        "locatorType": r["locator_type"] or "css",
        "locatorValue": r["locator_value"] or "",
        "fallbackLocators": _parse_json(r["fallback_locators_json"], []),
        "description": r["description"] or "",
        "updatedAt": r["updated_at"],
    }


def _case_wire(r) -> dict[str, Any]:
    return {
        "id": r["id"],
        "projectId": r["project_id"],
        "name": r["name"],
        "description": r["description"] or "",
        "startUrl": r["start_url"] or "",
        "steps": _parse_json(r["steps_json"], []),
        "tags": _parse_json(r["tags_json"], []),
        "enabled": bool(r["enabled"]),
        "lastStatus": r["last_status"],
        "lastRunId": r["last_run_id"],
        "createdAt": r["created_at"],
        "updatedAt": r["updated_at"],
    }


def _run_wire(r) -> dict[str, Any]:
    raw_diag = r["diagnostics_json"] if "diagnostics_json" in r.keys() else "{}"
    diag = _parse_json(raw_diag, {})
    return {
        "id": r["id"],
        "projectId": r["project_id"],
        "caseId": r["case_id"],
        "caseName": r["case_name"],
        "environmentName": r["environment_name"] or "",
        "baseUrl": r["base_url"] or "",
        "status": r["status"],
        "stepResults": _parse_json(r["step_results_json"], []),
        "consoleErrors": diag.get("consoleErrors") or [],
        "failedRequests": diag.get("failedRequests") or [],
        "healedCount": int(r["healed_count"] or 0),
        "durationMs": int(r["duration_ms"] or 0),
        "error": r["error"],
        "startedAt": r["started_at"],
        "finishedAt": r["finished_at"],
    }


@router.get("/api/ui/status")
def get_ui_runtime_status(_auth: AuthContext = require_project("viewer", token_scope="read")):
    return check_playwright_runtime()


class UiPagePayload(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    urlPath: str = "/"
    description: str = ""


@router.get("/api/ui/pages")
def list_ui_pages(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as conn:
        rows = conn.execute("SELECT * FROM ui_pages WHERE project_id=? ORDER BY updated_at DESC", (auth.project_id,)).fetchall()
    return {"items": [_page_wire(r) for r in rows]}


@router.post("/api/ui/pages")
def create_ui_page(body: UiPagePayload, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = uuid.uuid4().hex[:12]
    ts = rt.now()
    with rt.db() as conn:
        conn.execute(
            "INSERT INTO ui_pages (id, project_id, name, url_path, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (pid, auth.project_id, body.name.strip(), body.urlPath.strip() or "/", body.description.strip(), ts, ts),
        )
        row = conn.execute("SELECT * FROM ui_pages WHERE id=?", (pid,)).fetchone()
    return _page_wire(row)


@router.delete("/api/ui/pages/{page_id}")
def delete_ui_page(page_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as conn:
        row = conn.execute("SELECT id FROM ui_pages WHERE id=? AND project_id=?", (page_id, auth.project_id)).fetchone()
        if not row:
            raise HTTPException(404, "页面对象不存在")
        conn.execute("DELETE FROM ui_elements WHERE page_id=? AND project_id=?", (page_id, auth.project_id))
        conn.execute("DELETE FROM ui_pages WHERE id=? AND project_id=?", (page_id, auth.project_id))
    return {"deleted": page_id}


class UiPagePatchPayload(BaseModel):
    name: str | None = None
    urlPath: str | None = None
    description: str | None = None


@router.patch("/api/ui/pages/{page_id}")
def update_ui_page(page_id: str, body: UiPagePatchPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as conn:
        row = conn.execute("SELECT * FROM ui_pages WHERE id=? AND project_id=?", (page_id, auth.project_id)).fetchone()
        if not row:
            raise HTTPException(404, "页面对象不存在")
        updates: list[str] = []
        params: list[Any] = []
        if body.name is not None:
            updates.append("name=?")
            params.append(body.name.strip()[:120])
        if body.urlPath is not None:
            updates.append("url_path=?")
            params.append(body.urlPath.strip() or "/")
        if body.description is not None:
            updates.append("description=?")
            params.append(body.description.strip())
        updates.append("updated_at=?")
        params.append(rt.now())
        params.extend([page_id, auth.project_id])
        conn.execute(f"UPDATE ui_pages SET {', '.join(updates)} WHERE id=? AND project_id=?", tuple(params))
        updated = conn.execute("SELECT * FROM ui_pages WHERE id=?", (page_id,)).fetchone()
    return _page_wire(updated)


class UiElementPayload(BaseModel):
    pageId: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=120)
    locatorType: str = "css"
    locatorValue: str = Field(min_length=1)
    fallbackLocators: list[str] = Field(default_factory=list)
    description: str = ""


@router.get("/api/ui/elements")
def list_ui_elements(pageId: str | None = None, auth: AuthContext = require_project("viewer", token_scope="read")):
    sql = "SELECT * FROM ui_elements WHERE project_id=?"
    params: list[Any] = [auth.project_id]
    if pageId:
        sql += " AND page_id=?"
        params.append(pageId)
    sql += " ORDER BY updated_at DESC"
    with rt.db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return {"items": [_elem_wire(r) for r in rows]}


@router.post("/api/ui/elements")
def create_ui_element(body: UiElementPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    eid = uuid.uuid4().hex[:12]
    ts = rt.now()
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO ui_elements (id, project_id, page_id, name, locator_type, locator_value, fallback_locators_json, description, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                eid, auth.project_id, body.pageId, body.name.strip(),
                body.locatorType.strip().lower(), body.locatorValue.strip(),
                json.dumps(body.fallbackLocators, ensure_ascii=False),
                body.description.strip(), ts,
            ),
        )
        row = conn.execute("SELECT * FROM ui_elements WHERE id=?", (eid,)).fetchone()
    return _elem_wire(row)


@router.delete("/api/ui/elements/{elem_id}")
def delete_ui_element(elem_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as conn:
        conn.execute("DELETE FROM ui_elements WHERE id=? AND project_id=?", (elem_id, auth.project_id))
    return {"deleted": elem_id}


class AdoptHealPayload(BaseModel):
    fromLocator: str = Field(min_length=1, description="原主定位器，格式 type=value")
    toLocator: str = Field(min_length=1, description="自愈命中的新定位器，格式 type=value")


def _split_locator(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    if "=" in s and s.split("=", 1)[0].lower() in {"css", "xpath", "text", "testid", "placeholder", "role"}:
        k, v = s.split("=", 1)
        return k.strip().lower(), v.strip()
    return "css", s


@router.post("/api/ui/elements/adopt-heal")
def adopt_healed_locator(body: AdoptHealPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    """Promote a self-healed locator to primary on matching ui_elements and keep old primary as fallback."""
    old_type, old_val = _split_locator(body.fromLocator)
    new_type, new_val = _split_locator(body.toLocator)
    if not new_val:
        raise HTTPException(400, "新定位器无效")
    ts = rt.now()
    updated_count = 0
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT * FROM ui_elements WHERE project_id=? AND locator_value=?",
            (auth.project_id, old_val),
        ).fetchall()
        for row in rows:
            fbs = list(_parse_json(row["fallback_locators_json"], []))
            old_pair = f"{old_type}={old_val}"
            new_pair = f"{new_type}={new_val}"
            fbs = [fb for fb in fbs if fb != new_pair]
            if old_pair not in fbs:
                fbs.insert(0, old_pair)
            conn.execute(
                """UPDATE ui_elements
                   SET locator_type=?, locator_value=?, fallback_locators_json=?, updated_at=?
                   WHERE id=? AND project_id=?""",
                (new_type, new_val, json.dumps(fbs, ensure_ascii=False), ts, row["id"], auth.project_id),
            )
            updated_count += 1
    return {
        "updated": updated_count,
        "from": f"{old_type}={old_val}",
        "to": f"{new_type}={new_val}",
    }


class UiElementPatchPayload(BaseModel):
    pageId: str | None = None
    name: str | None = None
    locatorType: str | None = None
    locatorValue: str | None = None
    fallbackLocators: list[str] | None = None
    description: str | None = None


@router.patch("/api/ui/elements/{elem_id}")
def update_ui_element(elem_id: str, body: UiElementPatchPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as conn:
        row = conn.execute("SELECT * FROM ui_elements WHERE id=? AND project_id=?", (elem_id, auth.project_id)).fetchone()
        if not row:
            raise HTTPException(404, "元素不存在")
        updates: list[str] = []
        params: list[Any] = []
        if body.pageId is not None:
            updates.append("page_id=?")
            params.append(body.pageId)
        if body.name is not None:
            updates.append("name=?")
            params.append(body.name.strip()[:120])
        if body.locatorType is not None:
            updates.append("locator_type=?")
            params.append(body.locatorType.strip().lower())
        if body.locatorValue is not None:
            updates.append("locator_value=?")
            params.append(body.locatorValue.strip())
        if body.fallbackLocators is not None:
            updates.append("fallback_locators_json=?")
            params.append(json.dumps(body.fallbackLocators, ensure_ascii=False))
        if body.description is not None:
            updates.append("description=?")
            params.append(body.description.strip())
        updates.append("updated_at=?")
        params.append(rt.now())
        params.extend([elem_id, auth.project_id])
        conn.execute(f"UPDATE ui_elements SET {', '.join(updates)} WHERE id=? AND project_id=?", tuple(params))
        updated = conn.execute("SELECT * FROM ui_elements WHERE id=?", (elem_id,)).fetchone()
    return _elem_wire(updated)


class UiCasePayload(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    startUrl: str = "/"
    steps: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    enabled: bool = True


class UiCaseGeneratePayload(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    name: str | None = None
    startUrl: str = "/"
    pageId: str | None = None
    save: bool = True


class UiRunPayload(BaseModel):
    environmentId: str | None = None
    baseUrl: str | None = None
    headless: bool = True


@router.get("/api/ui/cases")
def list_ui_cases(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as conn:
        rows = conn.execute("SELECT * FROM ui_cases WHERE project_id=? ORDER BY updated_at DESC", (auth.project_id,)).fetchall()
    return {"items": [_case_wire(r) for r in rows]}


@router.post("/api/ui/cases")
def create_ui_case(body: UiCasePayload, auth: AuthContext = require_project("qa", token_scope="write")):
    cid = uuid.uuid4().hex[:12]
    ts = rt.now()
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO ui_cases (id, project_id, name, description, start_url, steps_json, tags_json, enabled, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                cid, auth.project_id, body.name.strip(), body.description.strip(), body.startUrl.strip() or "/",
                json.dumps(body.steps, ensure_ascii=False), json.dumps(body.tags, ensure_ascii=False),
                1 if body.enabled else 0, auth.user_id, ts, ts,
            ),
        )
        row = conn.execute("SELECT * FROM ui_cases WHERE id=?", (cid,)).fetchone()
    return _case_wire(row)


@router.post("/api/ui/cases/generate")
def generate_ui_case(body: UiCaseGeneratePayload, auth: AuthContext = require_project("qa", token_scope="write")):
    elems: list[dict[str, Any]] = []
    memories: list[str] = []
    llm_config = None
    with rt.db() as conn:
        if body.pageId:
            rows = conn.execute("SELECT * FROM ui_elements WHERE project_id=? AND page_id=?", (auth.project_id, body.pageId)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ui_elements WHERE project_id=? ORDER BY updated_at DESC LIMIT 35", (auth.project_id,)).fetchall()
        elems = [_elem_wire(r) for r in rows]
        mrows = conn.execute(
            "SELECT content FROM agent_memories WHERE scope=? ORDER BY updated_at DESC LIMIT 15",
            (f"ui:{auth.project_id}",),
        ).fetchall()
        memories = [r["content"] for r in mrows]
        try:
            llm_config = resolve_ai_connection(conn, auth.project_id, None)
        except Exception:
            llm_config = None

    steps, planner_mode = plan_ui_steps_with_llm(
        project_id=auth.project_id,
        goal=body.goal,
        start_url=body.startUrl,
        elements=elems,
        memories=memories,
        llm_config=llm_config,
        complete_fn=rt.complete if llm_config is not None else None,
    )
    title = (body.name or f"AI 生成：{body.goal[:36]}").strip()
    if not body.save:
        return {"name": title, "startUrl": body.startUrl, "steps": steps, "saved": False, "planner": planner_mode}
    cid = uuid.uuid4().hex[:12]
    ts = rt.now()
    tags = ["AI生成", "LLM规划" if planner_mode == "llm" else "规则模板"]
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO ui_cases (id, project_id, name, description, start_url, steps_json, tags_json, enabled, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (
                cid, auth.project_id, title, body.goal.strip(), body.startUrl.strip() or "/",
                json.dumps(steps, ensure_ascii=False), json.dumps(tags, ensure_ascii=False),
                auth.user_id, ts, ts,
            ),
        )
        row = conn.execute("SELECT * FROM ui_cases WHERE id=?", (cid,)).fetchone()
    return {**_case_wire(row), "saved": True, "planner": planner_mode}


@router.delete("/api/ui/cases/{case_id}")
def delete_ui_case(case_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as conn:
        conn.execute("DELETE FROM ui_cases WHERE id=? AND project_id=?", (case_id, auth.project_id))
    return {"deleted": case_id}


class UiCasePatchPayload(BaseModel):
    name: str | None = None
    description: str | None = None
    startUrl: str | None = None
    steps: list[dict[str, Any]] | None = None


@router.patch("/api/ui/cases/{case_id}")
def update_ui_case(case_id: str, body: UiCasePatchPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as conn:
        row = conn.execute("SELECT * FROM ui_cases WHERE id=? AND project_id=?", (case_id, auth.project_id)).fetchone()
        if not row:
            raise HTTPException(404, "UI 用例不存在")
        updates: list[str] = []
        params: list[Any] = []
        if body.name is not None:
            updates.append("name=?")
            params.append(body.name.strip())
        if body.description is not None:
            updates.append("description=?")
            params.append(body.description.strip())
        if body.startUrl is not None:
            updates.append("start_url=?")
            params.append(body.startUrl.strip() or "/")
        if body.steps is not None:
            updates.append("steps_json=?")
            params.append(json.dumps(body.steps, ensure_ascii=False))
        updates.append("updated_at=?")
        params.append(rt.now())
        params.extend([case_id, auth.project_id])
        conn.execute(f"UPDATE ui_cases SET {', '.join(updates)} WHERE id=? AND project_id=?", tuple(params))
        updated = conn.execute("SELECT * FROM ui_cases WHERE id=?", (case_id,)).fetchone()
    return _case_wire(updated)


def _extract_url_path(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return "/"
    if val.startswith(("http://", "https://")):
        parsed = urlparse(val)
        return parsed.path or "/"
    return val if val.startswith("/") else f"/{val}"


def _sync_run_to_pages_and_elements(
    conn,
    *,
    project_id: str,
    case_name: str,
    start_url: str,
    steps: list[dict[str, Any]],
    step_results: list[dict[str, Any]],
) -> dict[str, int]:
    """Automatically upsert visited pages & interacted/asserted elements from a UI run into ui_pages/ui_elements."""
    ts = rt.now()
    synced_pages = 0
    synced_elements = 0

    def ensure_page(raw_url: str, hint_name: str = "") -> str:
        nonlocal synced_pages
        path = _extract_url_path(raw_url)
        existing = conn.execute(
            "SELECT id FROM ui_pages WHERE project_id=? AND url_path=? LIMIT 1",
            (project_id, path),
        ).fetchone()
        if existing:
            return existing["id"]
        pid = uuid.uuid4().hex[:12]
        name = (hint_name or (f"页面 {path}" if path != "/" else "首页")).strip()[:120]
        conn.execute(
            "INSERT INTO ui_pages (id, project_id, name, url_path, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (pid, project_id, name, path, f"由 UI 用例「{case_name[:80]}」执行后自动同步", ts, ts),
        )
        synced_pages += 1
        return pid

    current_page_id = ensure_page(start_url or "/")
    interactive_actions = {"click", "fill", "press", "select", "assert_visible", "assert_text"}

    for idx, sr in enumerate(step_results):
        action = str(sr.get("action") or "").lower()
        step_def = steps[idx] if idx < len(steps) else {}
        if action in {"goto", "assert_url"}:
            url_val = str(sr.get("actual") or sr.get("target") or step_def.get("target") or "")
            if url_val and url_val != ".*":
                current_page_id = ensure_page(url_val)
            continue
        if action not in interactive_actions:
            continue

        loc_value = str(sr.get("target") or step_def.get("target") or "").strip()
        if not loc_value:
            continue
        loc_type = str(step_def.get("locatorType") or "css").strip().lower()
        fallbacks: list[str] = []
        raw_fbs = step_def.get("fallbackLocators")
        if isinstance(raw_fbs, list):
            fallbacks.extend(str(x).strip() for x in raw_fbs if str(x).strip())
        healed = sr.get("healed")
        if isinstance(healed, dict) and healed.get("to"):
            to_loc = str(healed["to"]).strip()
            if to_loc and to_loc not in fallbacks:
                fallbacks.insert(0, to_loc)

        elem_name = str(sr.get("description") or step_def.get("description") or f"{action}:{loc_value[:24]}").strip()[:120]
        existing = conn.execute(
            "SELECT id, fallback_locators_json FROM ui_elements WHERE project_id=? AND page_id=? AND locator_value=? LIMIT 1",
            (project_id, current_page_id, loc_value),
        ).fetchone()
        if existing:
            merged = list(_parse_json(existing["fallback_locators_json"], []))
            changed = False
            for fb in fallbacks:
                if fb not in merged:
                    merged.append(fb)
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE ui_elements SET fallback_locators_json=?, updated_at=? WHERE id=?",
                    (json.dumps(merged, ensure_ascii=False), ts, existing["id"]),
                )
            continue

        eid = uuid.uuid4().hex[:12]
        conn.execute(
            """INSERT INTO ui_elements
               (id, project_id, page_id, name, locator_type, locator_value, fallback_locators_json, description, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                eid, project_id, current_page_id, elem_name, loc_type, loc_value,
                json.dumps(fallbacks, ensure_ascii=False),
                f"来自 UI 用例「{case_name[:80]}」自动同步", ts,
            ),
        )
        synced_elements += 1

    return {"syncedPages": synced_pages, "syncedElements": synced_elements}


class UiExplorePayload(BaseModel):
    url: str = Field(min_length=1)
    environmentId: str | None = None
    maxElements: int = Field(default=30, ge=5, le=80)


@router.post("/api/ui/explore")
def explore_and_sync_ui_page(body: UiExplorePayload, auth: AuthContext = require_project("dev", token_scope="run")):
    """Explore a real page with Playwright, extract interactive locators, and upsert into ui_pages/ui_elements."""
    base_url = ""
    if body.environmentId:
        with rt.db() as conn:
            erow = conn.execute("SELECT base_url FROM environments WHERE id=? AND project_id=?", (body.environmentId, auth.project_id)).fetchone()
            if erow:
                base_url = erow["base_url"] or ""
    res = explore_ui_page(body.url, base_url=base_url, max_elements=body.maxElements)
    if not res.get("ok"):
        return res

    path = _extract_url_path(res.get("url") or body.url)
    ts = rt.now()
    synced_elements = 0
    with rt.db() as conn:
        existing_page = conn.execute(
            "SELECT id FROM ui_pages WHERE project_id=? AND url_path=? LIMIT 1",
            (auth.project_id, path),
        ).fetchone()
        if existing_page:
            page_id = existing_page["id"]
            if res.get("title"):
                conn.execute("UPDATE ui_pages SET name=?, updated_at=? WHERE id=?", (res["title"][:120], ts, page_id))
        else:
            page_id = uuid.uuid4().hex[:12]
            conn.execute(
                "INSERT INTO ui_pages (id, project_id, name, url_path, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (page_id, auth.project_id, (res.get("title") or f"页面 {path}")[:120], path, "Playwright 实时探索自动登记", ts, ts),
            )
        for el in res.get("elements") or []:
            loc_val = str(el.get("locatorValue") or "").strip()
            if not loc_val:
                continue
            dup = conn.execute(
                "SELECT id FROM ui_elements WHERE project_id=? AND page_id=? AND locator_value=? LIMIT 1",
                (auth.project_id, page_id, loc_val),
            ).fetchone()
            if dup:
                continue
            conn.execute(
                """INSERT INTO ui_elements (id, project_id, page_id, name, locator_type, locator_value, fallback_locators_json, description, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    uuid.uuid4().hex[:12], auth.project_id, page_id,
                    str(el.get("name") or loc_val)[:120],
                    str(el.get("locatorType") or "css"),
                    loc_val,
                    json.dumps(el.get("fallbackLocators") or [], ensure_ascii=False),
                    f"实时探索标签 <{el.get('tag', '')}>",
                    ts,
                ),
            )
            synced_elements += 1
    return {**res, "pageId": page_id, "urlPath": path, "syncedElements": synced_elements}


class UiMemoryPayload(BaseModel):
    content: str = Field(min_length=2, max_length=1000)


@router.get("/api/ui/memories")
def list_ui_memories(auth: AuthContext = require_project("viewer", token_scope="read")):
    """List UI-automation-only memories strictly isolated via scope='ui:<project_id>'."""
    scope = f"ui:{auth.project_id}"
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT id, memory_key, content, updated_at FROM agent_memories WHERE scope=? ORDER BY updated_at DESC LIMIT 50",
            (scope,),
        ).fetchall()
    return {
        "scope": scope,
        "items": [{"id": r["id"], "key": r["memory_key"], "content": r["content"], "updatedAt": r["updated_at"]} for r in rows],
    }


@router.post("/api/ui/memories")
def save_ui_memory(body: UiMemoryPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    """Save a UI-specific rule or locator lesson into isolated scope='ui:<project_id>'."""
    text = body.content.strip()
    if contains_private_value(text):
        raise HTTPException(400, "UI 记忆疑似包含明文密码/Token/密钥，请脱敏后再保存")
    scope = f"ui:{auth.project_id}"
    mem_key = f"ui-{uuid.uuid4().hex[:10]}"
    ts = rt.now()
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO agent_memories (scope, memory_key, content, embedding_json, created_at, updated_at)
               VALUES (?, ?, ?, '[]', ?, ?)""",
            (scope, mem_key, text, ts, ts),
        )
    return {"scope": scope, "key": mem_key, "content": text, "updatedAt": ts}


@router.post("/api/ui/cases/{case_id}/run")
def run_ui_case(case_id: str, body: UiRunPayload, auth: AuthContext = require_project("dev", token_scope="run")):
    with rt.db() as conn:
        crow = conn.execute("SELECT * FROM ui_cases WHERE id=? AND project_id=?", (case_id, auth.project_id)).fetchone()
        if not crow:
            raise HTTPException(404, "UI 用例不存在")
        env_name = ""
        base_url = (body.baseUrl or "").strip()
        env_vars: dict[str, str] = {}
        if body.environmentId:
            erow = conn.execute("SELECT * FROM environments WHERE id=? AND project_id=?", (body.environmentId, auth.project_id)).fetchone()
            if erow:
                env_name = erow["name"]
                if not base_url:
                    base_url = erow["base_url"] or ""
                try:
                    raw_vars = json.loads(erow["variables_json"] or "{}")
                    if isinstance(raw_vars, dict):
                        env_vars = {str(k): str(v) for k, v in raw_vars.items()}
                except Exception:
                    pass
        elem_rows = conn.execute("SELECT * FROM ui_elements WHERE project_id=?", (auth.project_id,)).fetchall()
        element_map = {r["id"]: _elem_wire(r) for r in elem_rows}

    steps = _parse_json(crow["steps_json"], [])
    started_at = rt.now()
    outcome = execute_ui_case(
        steps=steps,
        base_url=base_url,
        start_url=crow["start_url"] or "/",
        variables=env_vars,
        element_map=element_map,
        headless=body.headless,
    )
    run_id = uuid.uuid4().hex[:12]
    finished_at = rt.now()
    diagnostics = {
        "consoleErrors": outcome.get("consoleErrors") or [],
        "failedRequests": outcome.get("failedRequests") or [],
    }
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO ui_runs
               (id, project_id, case_id, case_name, environment_name, base_url, status, step_results_json, diagnostics_json, healed_count, duration_ms, error, started_at, finished_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, auth.project_id, case_id, crow["name"], env_name, base_url,
                outcome["status"], json.dumps(outcome["stepResults"], ensure_ascii=False),
                json.dumps(diagnostics, ensure_ascii=False),
                outcome["healedCount"], outcome["durationMs"], outcome.get("error"),
                started_at, finished_at,
            ),
        )
        conn.execute(
            "UPDATE ui_cases SET last_status=?, last_run_id=?, updated_at=? WHERE id=? AND project_id=?",
            (outcome["status"], run_id, finished_at, case_id, auth.project_id),
        )
        sync_info = {"syncedPages": 0, "syncedElements": 0}
        if outcome["status"] != "unavailable" and outcome["stepResults"]:
            sync_info = _sync_run_to_pages_and_elements(
                conn,
                project_id=auth.project_id,
                case_name=crow["name"],
                start_url=crow["start_url"] or "/",
                steps=steps,
                step_results=outcome["stepResults"],
            )
        rrow = conn.execute("SELECT * FROM ui_runs WHERE id=?", (run_id,)).fetchone()
    return {**_run_wire(rrow), **sync_info}


@router.get("/api/ui/runs")
def list_ui_runs(caseId: str | None = None, auth: AuthContext = require_project("viewer", token_scope="read")):
    sql = "SELECT * FROM ui_runs WHERE project_id=?"
    params: list[Any] = [auth.project_id]
    if caseId:
        sql += " AND case_id=?"
        params.append(caseId)
    sql += " ORDER BY started_at DESC LIMIT 50"
    with rt.db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return {"items": [_run_wire(r) for r in rows]}


class UiGraphPayload(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    startUrl: str = "/"
    environmentId: str | None = None
    headless: bool = True
    maxAttempts: int = Field(default=2, ge=1, le=3)


@router.post("/api/ui/agent/run-graph")
def run_ui_graph_endpoint(body: UiGraphPayload, auth: AuthContext = require_project("dev", token_scope="run")):
    """Execute the LangGraph StateGraph UI Agent loop: explore -> plan -> run -> heal/sync_assets."""
    from ..services.ui_graph import run_ui_agent_graph

    env_name = ""
    base_url = ""
    env_vars: dict[str, str] = {}
    llm_config = None
    with rt.db() as conn:
        if body.environmentId:
            erow = conn.execute(
                "SELECT * FROM environments WHERE id=? AND project_id=?",
                (body.environmentId, auth.project_id),
            ).fetchone()
            if erow:
                env_name = erow["name"] or ""
                base_url = erow["base_url"] or ""
                try:
                    raw_vars = json.loads(erow["variables_json"] or "{}")
                    if isinstance(raw_vars, dict):
                        env_vars = {str(k): str(v) for k, v in raw_vars.items()}
                except Exception:
                    pass
        try:
            llm_config = resolve_ai_connection(conn, auth.project_id, None)
        except Exception:
            llm_config = None

    effective_url = (body.startUrl or "/").strip()
    if effective_url == "/":
        import re as _re
        m = _re.search(r"https?://[^\s,，;；\"')]+", body.goal)
        if m:
            effective_url = m.group(0)

    return run_ui_agent_graph(
        project_id=auth.project_id,
        user_id=auth.user_id,
        goal=body.goal.strip(),
        start_url=effective_url,
        base_url=base_url,
        environment_id=body.environmentId,
        environment_name=env_name,
        variables=env_vars,
        headless=body.headless,
        max_attempts=body.maxAttempts,
        llm_config=llm_config,
        complete_fn=rt.complete if llm_config is not None else None,
        save_assets=True,
    )

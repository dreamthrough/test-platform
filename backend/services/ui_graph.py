"""LangGraph StateGraph orchestration for the isolated Playwright UI Automation Agent.

Flow:
  explore -> plan -> run -> (conditional)
                              ├─ passed -> sync_assets -> END
                              ├─ failed (retries left & healable) -> heal -> run
                              └─ failed/unavailable -> heal -> END
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from ..runtime import rt
from .ui_runner import execute_ui_case, explore_ui_page, plan_ui_steps_with_llm


class UiAgentState(TypedDict, total=False):
    project_id: str
    user_id: str | None
    goal: str
    start_url: str
    base_url: str
    environment_id: str | None
    environment_name: str
    variables: dict[str, str]
    headless: bool
    llm_config: Any
    complete_fn: Any

    # Working state
    attempt: int
    max_attempts: int
    explored_elements: list[dict[str, Any]]
    ui_memories: list[str]
    steps: list[dict[str, Any]]
    planner_mode: str
    case_id: str | None
    run_id: str | None
    run_outcome: dict[str, Any]
    heal_suggestions: list[dict[str, str]]
    graph_trace: list[dict[str, Any]]
    synced: dict[str, int]
    save_assets: bool


def _append_trace(state: UiAgentState, node: str, status: str, started: float, summary: str) -> list[dict[str, Any]]:
    trace = list(state.get("graph_trace") or [])
    trace.append({
        "node": node,
        "status": status,
        "durationMs": int((time.perf_counter() - started) * 1000),
        "summary": summary,
    })
    return trace


def build_ui_agent_graph(
    *,
    explore_fn=explore_ui_page,
    plan_fn=plan_ui_steps_with_llm,
    execute_fn=execute_ui_case,
):
    """Compile the Playwright UI Automation Agent LangGraph StateGraph."""

    def node_explore(state: UiAgentState) -> UiAgentState:
        t0 = time.perf_counter()
        url = state.get("start_url") or "/"
        base_url = state.get("base_url") or ""
        project_id = state["project_id"]

        # Pull isolated UI memories (`ui:<project_id>`) and existing elements
        memories: list[str] = []
        existing_elems: list[dict[str, Any]] = []
        with rt.db() as conn:
            mrows = conn.execute(
                "SELECT content FROM agent_memories WHERE scope=? ORDER BY updated_at DESC LIMIT 15",
                (f"ui:{project_id}",),
            ).fetchall()
            memories = [r["content"] for r in mrows]
            erows = conn.execute(
                "SELECT name, locator_type, locator_value, fallback_locators_json FROM ui_elements WHERE project_id=? ORDER BY updated_at DESC LIMIT 35",
                (project_id,),
            ).fetchall()
            for r in erows:
                try:
                    fbs = json.loads(r["fallback_locators_json"] or "[]")
                except Exception:
                    fbs = []
                existing_elems.append({
                    "name": r["name"],
                    "locatorType": r["locator_type"],
                    "locatorValue": r["locator_value"],
                    "fallbackLocators": fbs,
                })

        snap = explore_fn(url, base_url=base_url, max_elements=30)
        explored = snap.get("elements") or existing_elems
        ok = bool(snap.get("ok"))
        summary = (
            f"探索页面识别 {len(explored)} 个元素"
            if ok
            else f"探索降级，复用已有元素 {len(existing_elems)} 个"
        )
        return {
            "explored_elements": explored,
            "ui_memories": memories,
            "graph_trace": _append_trace(state, "explore", "ok" if ok else "fallback", t0, summary),
        }

    def node_plan(state: UiAgentState) -> UiAgentState:
        t0 = time.perf_counter()
        steps, mode = plan_fn(
            project_id=state["project_id"],
            goal=state["goal"],
            start_url=state.get("start_url") or "/",
            elements=state.get("explored_elements") or [],
            memories=state.get("ui_memories") or [],
            llm_config=state.get("llm_config"),
            complete_fn=state.get("complete_fn"),
        )
        return {
            "steps": steps,
            "planner_mode": mode,
            "attempt": 0,
            "graph_trace": _append_trace(
                state, "plan", "ok", t0, f"规划 {len(steps)} 步 Playwright 用例（{mode}）"
            ),
        }

    def node_run(state: UiAgentState) -> UiAgentState:
        t0 = time.perf_counter()
        attempt = int(state.get("attempt") or 0) + 1
        outcome = execute_fn(
            steps=state.get("steps") or [],
            base_url=state.get("base_url") or "",
            start_url=state.get("start_url") or "/",
            variables=state.get("variables") or {},
            element_map={},
            headless=bool(state.get("headless", True)),
        )
        status = str(outcome.get("status") or "error")
        summary = f"第 {attempt} 次执行：{status}（自愈 {outcome.get('healedCount', 0)} 处）"
        return {
            "attempt": attempt,
            "run_outcome": outcome,
            "graph_trace": _append_trace(state, "run", status, t0, summary),
        }

    def node_heal(state: UiAgentState) -> UiAgentState:
        t0 = time.perf_counter()
        outcome = state.get("run_outcome") or {}
        suggestions: list[dict[str, str]] = list(state.get("heal_suggestions") or [])
        steps = [dict(s) for s in (state.get("steps") or [])]
        healed_applied = False

        for sr in outcome.get("stepResults") or []:
            if sr.get("healed"):
                suggestions.append({
                    "from": str(sr["healed"].get("from") or ""),
                    "to": str(sr["healed"].get("to") or ""),
                    "reason": f"步骤 {sr.get('index')} 执行期自动回退命中新定位器",
                })
            elif not sr.get("passed") and sr.get("target"):
                failed_target = str(sr.get("target"))
                # Try to find a matching real explored element by name/text fallback
                match = next(
                    (
                        el for el in (state.get("explored_elements") or [])
                        if el.get("locatorValue") and el["locatorValue"] != failed_target
                        and any(tok and tok in f"{el.get('name', '')} {el.get('locatorValue', '')}" for tok in (sr.get("description") or "").split())
                    ),
                    None,
                )
                if match:
                    new_loc = f"{match['locatorType']}={match['locatorValue']}"
                    suggestions.append({
                        "from": failed_target,
                        "to": new_loc,
                        "reason": f"步骤 {sr.get('index')} 失败，根据实时探索元素推荐替换定位器",
                    })
                    idx = int(sr.get("index", 1)) - 1
                    if 0 <= idx < len(steps):
                        steps[idx]["locatorType"] = match["locatorType"]
                        steps[idx]["target"] = match["locatorValue"]
                        healed_applied = True

        summary = (
            f"生成 {len(suggestions)} 条自愈建议并准备重试"
            if healed_applied
            else f"诊断完成，共 {len(suggestions)} 条自愈建议"
        )
        return {
            "steps": steps,
            "heal_suggestions": suggestions,
            "graph_trace": _append_trace(state, "heal", "ok", t0, summary),
        }

    def node_sync_assets(state: UiAgentState) -> UiAgentState:
        t0 = time.perf_counter()
        synced = {"syncedPages": 0, "syncedElements": 0}
        case_id = state.get("case_id")
        run_id = state.get("run_id")
        if state.get("save_assets", True):
            from ..routers.ui_automation import _sync_run_to_pages_and_elements

            outcome = state.get("run_outcome") or {}
            ts = rt.now()
            case_id = uuid.uuid4().hex[:12]
            run_id = uuid.uuid4().hex[:12]
            title = f"Graph：{state['goal'][:36]}"
            tags = ["LangGraph", "LLM规划" if state.get("planner_mode") == "llm" else "规则模板"]
            diagnostics = {
                "consoleErrors": outcome.get("consoleErrors") or [],
                "failedRequests": outcome.get("failedRequests") or [],
            }
            with rt.db() as conn:
                conn.execute(
                    """INSERT INTO ui_cases
                       (id, project_id, name, description, start_url, steps_json, tags_json, enabled, last_status, last_run_id, created_by, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
                    (
                        case_id, state["project_id"], title, state["goal"], state.get("start_url") or "/",
                        json.dumps(state.get("steps") or [], ensure_ascii=False),
                        json.dumps(tags, ensure_ascii=False),
                        outcome.get("status") or "passed", run_id, state.get("user_id"), ts, ts,
                    ),
                )
                conn.execute(
                    """INSERT INTO ui_runs
                       (id, project_id, case_id, case_name, environment_name, base_url, status, step_results_json, diagnostics_json, healed_count, duration_ms, error, started_at, finished_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id, state["project_id"], case_id, title,
                        state.get("environment_name") or "", state.get("base_url") or "",
                        outcome.get("status") or "unknown",
                        json.dumps(outcome.get("stepResults") or [], ensure_ascii=False),
                        json.dumps(diagnostics, ensure_ascii=False),
                        int(outcome.get("healedCount") or 0),
                        int(outcome.get("durationMs") or 0),
                        outcome.get("error"), ts, ts,
                    ),
                )
                if outcome.get("status") != "unavailable" and outcome.get("stepResults"):
                    synced = _sync_run_to_pages_and_elements(
                        conn,
                        project_id=state["project_id"],
                        case_name=title,
                        start_url=state.get("start_url") or "/",
                        steps=state.get("steps") or [],
                        step_results=outcome.get("stepResults") or [],
                    )
        return {
            "case_id": case_id,
            "run_id": run_id,
            "synced": synced,
            "graph_trace": _append_trace(
                state, "sync_assets", "ok", t0,
                f"已落库用例/报告并同步 {synced['syncedPages']} 页面、{synced['syncedElements']} 元素",
            ),
        }

    def route_after_run(state: UiAgentState) -> Literal["sync_assets", "heal"]:
        outcome = state.get("run_outcome") or {}
        if outcome.get("status") == "passed":
            return "sync_assets"
        return "heal"

    def route_after_heal(state: UiAgentState) -> Literal["run", "sync_assets"]:
        attempt = int(state.get("attempt") or 1)
        max_attempts = max(1, int(state.get("max_attempts") or 1))
        outcome = state.get("run_outcome") or {}
        # Only retry if we have attempts remaining AND run wasn't unavailable
        if attempt < max_attempts and outcome.get("status") == "failed":
            return "run"
        return "sync_assets"

    graph = StateGraph(UiAgentState)
    graph.add_node("explore", node_explore)
    graph.add_node("plan", node_plan)
    graph.add_node("run", node_run)
    graph.add_node("heal", node_heal)
    graph.add_node("sync_assets", node_sync_assets)

    graph.set_entry_point("explore")
    graph.add_edge("explore", "plan")
    graph.add_edge("plan", "run")
    graph.add_conditional_edges("run", route_after_run, {"sync_assets": "sync_assets", "heal": "heal"})
    graph.add_conditional_edges("heal", route_after_heal, {"run": "run", "sync_assets": "sync_assets"})
    graph.add_edge("sync_assets", END)

    return graph.compile()


def run_ui_agent_graph(
    *,
    project_id: str,
    user_id: str | None,
    goal: str,
    start_url: str = "/",
    base_url: str = "",
    environment_id: str | None = None,
    environment_name: str = "",
    variables: dict[str, str] | None = None,
    headless: bool = True,
    max_attempts: int = 2,
    llm_config: Any = None,
    complete_fn: Any = None,
    save_assets: bool = True,
) -> dict[str, Any]:
    """Execute the compiled UI Agent LangGraph pipeline and return a structured report."""
    app = build_ui_agent_graph()
    final_state = app.invoke({
        "project_id": project_id,
        "user_id": user_id,
        "goal": goal,
        "start_url": start_url,
        "base_url": base_url,
        "environment_id": environment_id,
        "environment_name": environment_name,
        "variables": variables or {},
        "headless": headless,
        "max_attempts": max(1, min(3, max_attempts)),
        "llm_config": llm_config,
        "complete_fn": complete_fn,
        "save_assets": save_assets,
        "graph_trace": [],
        "heal_suggestions": [],
    })
    outcome = final_state.get("run_outcome") or {}
    return {
        "framework": "langgraph",
        "caseId": final_state.get("case_id"),
        "runId": final_state.get("run_id"),
        "status": outcome.get("status") or "unknown",
        "planner": final_state.get("planner_mode") or "fallback",
        "attempts": final_state.get("attempt") or 1,
        "steps": final_state.get("steps") or [],
        "run": outcome,
        "healSuggestions": final_state.get("heal_suggestions") or [],
        "synced": final_state.get("synced") or {"syncedPages": 0, "syncedElements": 0},
        "graphTrace": final_state.get("graph_trace") or [],
    }

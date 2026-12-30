"""LangGraph StateGraph for `failure-triage-and-heal` SOP.

Flow:
  fetch_evidence -> classify -> (conditional)
                                  ├─ stale_case -> propose_patch -> END
                                  ├─ auth_env   -> check_env     -> END
                                  └─ bug        -> propose_defect -> END
"""
from __future__ import annotations

import json
import time
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from ..agent_tools import ToolContext, invoke_tool
from ..runtime import rt


class TriageState(TypedDict, total=False):
    project_id: str
    user_id: str | None
    run_id: str

    # Working state
    run_detail: dict[str, Any]
    clusters: list[dict[str, Any]]
    classification: Literal["stale_case", "auth_env", "bug", "passed"]
    actions: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    summary: str
    graph_trace: list[dict[str, Any]]


def _append_trace(state: TriageState, node: str, status: str, started: float, summary: str) -> list[dict[str, Any]]:
    trace = list(state.get("graph_trace") or [])
    trace.append({
        "node": node,
        "status": status,
        "durationMs": int((time.perf_counter() - started) * 1000),
        "summary": summary,
    })
    return trace


def build_triage_heal_graph():
    """Compile the failure-triage-and-heal LangGraph StateGraph."""

    def node_fetch_evidence(state: TriageState) -> TriageState:
        t0 = time.perf_counter()
        ctx = ToolContext(
            project_id=state["project_id"],
            user_id=state.get("user_id") or "triage-graph",
            allow_write=False,
            allow_execute=False,
        )
        detail = invoke_tool("run_get", {"runId": state["run_id"]}, ctx)
        clusters = list(detail.get("failureClusters") or [])
        failed_count = sum(1 for r in (detail.get("results") or []) if r.get("outcome") in {"failed", "error"})
        return {
            "run_detail": detail,
            "clusters": clusters,
            "pending_tool_calls": [],
            "actions": [],
            "graph_trace": _append_trace(
                state,
                "fetch_evidence",
                "ok",
                t0,
                f"取证报告 #{state['run_id']}：{failed_count} 条失败，{len(clusters)} 类根因聚类",
            ),
        }

    def node_classify(state: TriageState) -> TriageState:
        t0 = time.perf_counter()
        detail = state.get("run_detail") or {}
        results = detail.get("results") or []
        failed = [r for r in results if r.get("outcome") in {"failed", "error"}]

        if not failed:
            return {
                "classification": "passed",
                "summary": f"报告 #{state['run_id']} 无失败用例，无需自愈。",
                "graph_trace": _append_trace(state, "classify", "ok", t0, "全部通过，无需处理"),
            }

        has_auth_env = any(
            (r.get("actualStatus") in {401, 403} and r.get("expectedStatus") not in {401, 403})
            for r in failed
        )
        has_candidate_path = any(
            fa.get("candidatePath") and fa.get("candidatePassed") is True
            for r in failed
            for fa in (r.get("failedAssertions") or [])
        )
        if has_auth_env:
            cls: Literal["stale_case", "auth_env", "bug", "passed"] = "auth_env"
            reason = "检测到 401/403 鉴权或权限拒绝（严禁篡改断言预期，应排查凭证/权限）"
        elif has_candidate_path:
            cls = "stale_case"
            reason = "检测到响应体存在候选路径（如 $.data.*）且候选断言可通过"
        else:
            cls = "bug"
            reason = "未发现明显鉴权或断言路径包裹错误，疑似服务端缺陷/业务逻辑异常"

        return {
            "classification": cls,
            "summary": reason,
            "graph_trace": _append_trace(state, "classify", "ok", t0, f"分类结果：{cls}（{reason}）"),
        }

    def node_propose_patch(state: TriageState) -> TriageState:
        t0 = time.perf_counter()
        detail = state.get("run_detail") or {}
        pending: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []

        for r in detail.get("results") or []:
            if r.get("outcome") not in {"failed", "error"}:
                continue
            fixes = [
                fa for fa in (r.get("failedAssertions") or [])
                if fa.get("candidatePath") and fa.get("candidatePassed") is True
            ]
            if not fixes:
                continue
            case_id = str(r.get("id") or "")
            new_assertions = []
            for fa in fixes:
                new_assertions.append({
                    "type": fa.get("type") or "jsonpath",
                    "target": fa["candidatePath"],
                    "operator": fa.get("operator") or "eq",
                    "expected": fa.get("expected"),
                })
            pending.append({
                "tool": "case_update",
                "risk": "write",
                "requiresConfirmation": True,
                "arguments": {"caseId": case_id, "assertions": new_assertions},
                "reason": f"将用例「{r.get('name')}」断言路径修正为已验证通过的候选路径",
            })
            actions.append({
                "kind": "patch_assertion",
                "caseId": case_id,
                "caseName": r.get("name"),
                "fixes": [{"from": f.get("target"), "to": f["candidatePath"]} for f in fixes],
            })

        return {
            "pending_tool_calls": pending,
            "actions": actions,
            "graph_trace": _append_trace(
                state, "propose_patch", "confirm_required", t0, f"生成 {len(pending)} 条 case_update 断言修复建议（待人工确认）"
            ),
        }

    def node_check_env(state: TriageState) -> TriageState:
        t0 = time.perf_counter()
        env_items: list[dict[str, Any]] = []
        with rt.db() as conn:
            rows = conn.execute(
                "SELECT id, name, base_url, is_active FROM environments WHERE project_id=? ORDER BY is_active DESC",
                (state["project_id"],),
            ).fetchall()
            env_items = [dict(r) for r in rows]

        actions = [{
            "kind": "env_auth_checklist",
            "environments": env_items,
            "guidance": [
                "核对当前执行环境的 access_token / X-Test-Key / 自动登录账号是否具备该接口权限（如 STAFF/ADMIN）",
                "切勿为了变绿把断言预期改成 401/403",
                "修复环境凭据后重新执行该报告进行复测验证",
            ],
        }]
        return {
            "actions": actions,
            "graph_trace": _append_trace(
                state, "check_env", "ok", t0, f"输出鉴权/环境排查清单（涉及 {len(env_items)} 个环境）"
            ),
        }

    def node_propose_defect(state: TriageState) -> TriageState:
        t0 = time.perf_counter()
        detail = state.get("run_detail") or {}
        pending: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []

        for r in detail.get("results") or []:
            if r.get("outcome") not in {"failed", "error"}:
                continue
            status_code = r.get("actualStatus")
            sev = "critical" if (status_code and status_code >= 500) else "major"
            title = f"[接口缺陷] {r.get('name') or state['run_id']}"
            summary = f"报告 #{state['run_id']} 执行失败：预期 HTTP {r.get('expectedStatus')}，实际 HTTP {status_code}。"
            pending.append({
                "tool": "defect_create",
                "risk": "write",
                "requiresConfirmation": True,
                "arguments": {
                    "title": title,
                    "severity": sev,
                    "runId": state["run_id"],
                    "caseId": str(r.get("id") or "") or None,
                    "caseName": str(r.get("name") or ""),
                    "summary": summary,
                },
                "reason": "疑似服务端异常或业务缺陷，建议人工确认后提单跟踪",
            })
            actions.append({
                "kind": "defect_proposal",
                "severity": sev,
                "title": title,
                "caseName": r.get("name"),
            })
            if len(pending) >= 5:
                break

        return {
            "pending_tool_calls": pending,
            "actions": actions,
            "graph_trace": _append_trace(
                state, "propose_defect", "confirm_required", t0, f"生成 {len(pending)} 条缺陷提单建议（待人工确认）"
            ),
        }

    def route_after_classify(state: TriageState) -> Literal["propose_patch", "check_env", "propose_defect", "__end__"]:
        cls = state.get("classification")
        if cls == "stale_case":
            return "propose_patch"
        if cls == "auth_env":
            return "check_env"
        if cls == "bug":
            return "propose_defect"
        return "__end__"

    graph = StateGraph(TriageState)
    graph.add_node("fetch_evidence", node_fetch_evidence)
    graph.add_node("classify", node_classify)
    graph.add_node("propose_patch", node_propose_patch)
    graph.add_node("check_env", node_check_env)
    graph.add_node("propose_defect", node_propose_defect)

    graph.set_entry_point("fetch_evidence")
    graph.add_edge("fetch_evidence", "classify")
    graph.add_conditional_edges(
        "classify",
        route_after_classify,
        {
            "propose_patch": "propose_patch",
            "check_env": "check_env",
            "propose_defect": "propose_defect",
            "__end__": END,
        },
    )
    graph.add_edge("propose_patch", END)
    graph.add_edge("check_env", END)
    graph.add_edge("propose_defect", END)
    return graph.compile()


def run_triage_heal_graph(*, project_id: str, user_id: str | None, run_id: str) -> dict[str, Any]:
    app = build_triage_heal_graph()
    final = app.invoke({
        "project_id": project_id,
        "user_id": user_id,
        "run_id": run_id,
        "graph_trace": [],
    })
    return {
        "framework": "langgraph",
        "skill": "failure-triage-and-heal",
        "runId": run_id,
        "classification": final.get("classification") or "unknown",
        "summary": final.get("summary") or "",
        "clusters": final.get("clusters") or [],
        "actions": final.get("actions") or [],
        "pendingToolCalls": final.get("pending_tool_calls") or [],
        "graphTrace": final.get("graph_trace") or [],
    }

"""LangGraph parallel Fan-out / Fan-in StateGraph for `release-regression-gate`.

Flow:
           ┌─ check_spec_diff    ─┐
  start ───┼─ check_coverage     ─┼──▶ decide_gate (go | warn | no_go) ──▶ END
           ├─ check_case_quality ─┤
           └─ check_env          ─┘
"""
from __future__ import annotations

import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, StateGraph

from ..agent_tools import ToolContext, invoke_tool
from ..runtime import rt


class ReleaseGateState(TypedDict, total=False):
    project_id: str
    user_id: str | None

    # Branch outputs (each branch owns its own key for safe parallel fan-out)
    spec_diff_summary: dict[str, Any]
    coverage_summary: dict[str, Any]
    quality_summary: dict[str, Any]
    env_summary: dict[str, Any]

    # Fan-in decision
    decision: str
    blockers: list[str]
    warnings: list[str]
    recommendations: list[str]

    # Reducer appends parallel branch traces safely without overwriting
    graph_trace: Annotated[list[dict[str, Any]], operator.add]


def _ro_ctx(state: ReleaseGateState) -> ToolContext:
    return ToolContext(
        project_id=state["project_id"],
        user_id=state.get("user_id") or "release-gate",
        allow_write=False,
        allow_execute=False,
    )


def build_release_gate_graph():
    """Compile the parallel fan-out / fan-in release-regression-gate LangGraph."""

    def node_start(_state: ReleaseGateState) -> ReleaseGateState:
        return {"graph_trace": [{"node": "start", "status": "ok", "durationMs": 0, "summary": "启动发版门禁并行检查"}]}

    def node_check_spec_diff(state: ReleaseGateState) -> ReleaseGateState:
        t0 = time.perf_counter()
        diffs = invoke_tool("spec_diff_list", {}, _ro_ctx(state))
        items = diffs.get("items") or []
        breaking = sum(int(i.get("breakingCount") or 0) for i in items[:3])
        return {
            "spec_diff_summary": {"diffCount": len(items), "recentBreakingCount": breaking},
            "graph_trace": [{
                "node": "check_spec_diff",
                "status": "warn" if breaking > 0 else "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"发现 {len(items)} 份文档变更，近期破坏性变更 {breaking} 处",
            }],
        }

    def node_check_coverage(state: ReleaseGateState) -> ReleaseGateState:
        t0 = time.perf_counter()
        gap = invoke_tool("coverage_gap_scan", {}, _ro_ctx(state))
        summary = gap.get("summary") or {}
        rate = float(summary.get("coverageRate") or 0.0)
        return {
            "coverage_summary": summary,
            "graph_trace": [{
                "node": "check_coverage",
                "status": "warn" if rate < 60.0 and (summary.get("totalEndpoints") or 0) > 0 else "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"接口覆盖率 {rate}%（未覆盖 {summary.get('uncoveredCount', 0)} 个）",
            }],
        }

    def node_check_case_quality(state: ReleaseGateState) -> ReleaseGateState:
        t0 = time.perf_counter()
        review = invoke_tool("case_review", {}, _ro_ctx(state))
        summary = review.get("summary") or {}
        invalid = int(summary.get("invalid") or 0)
        return {
            "quality_summary": summary,
            "graph_trace": [{
                "node": "check_case_quality",
                "status": "fail" if invalid > 0 else "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"共体检 {summary.get('total', 0)} 条用例（硬性缺陷 {invalid}，无断言 {summary.get('unverified', 0)}）",
            }],
        }

    def node_check_env(state: ReleaseGateState) -> ReleaseGateState:
        t0 = time.perf_counter()
        with rt.db() as conn:
            envs = conn.execute(
                "SELECT id, name, base_url, is_active FROM environments WHERE project_id=?",
                (state["project_id"],),
            ).fetchall()
            open_defects = int(conn.execute(
                "SELECT COUNT(*) FROM defects WHERE project_id=? AND status IN ('open', 'confirmed', 'in_progress') AND severity IN ('blocker', 'critical')",
                (state["project_id"],),
            ).fetchone()[0])
        active_env = next((e for e in envs if e["is_active"]), envs[0] if envs else None)
        has_base = bool(active_env and (active_env["base_url"] or "").strip())
        return {
            "env_summary": {
                "envCount": len(envs),
                "activeEnv": active_env["name"] if active_env else None,
                "hasBaseUrl": has_base,
                "criticalOpenDefects": open_defects,
            },
            "graph_trace": [{
                "node": "check_env",
                "status": "fail" if open_defects > 0 else ("warn" if not has_base else "ok"),
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"活跃环境 {active_env['name'] if active_env else '无'}，未关闭严重/阻断缺陷 {open_defects} 个",
            }],
        }

    def node_decide_gate(state: ReleaseGateState) -> ReleaseGateState:
        t0 = time.perf_counter()
        blockers: list[str] = []
        warnings: list[str] = []
        recommendations: list[str] = []

        env_s = state.get("env_summary") or {}
        qual_s = state.get("quality_summary") or {}
        cov_s = state.get("coverage_summary") or {}
        diff_s = state.get("spec_diff_summary") or {}

        if int(env_s.get("criticalOpenDefects") or 0) > 0:
            blockers.append(f"存在 {env_s['criticalOpenDefects']} 个未关闭的 critical/blocker 缺陷")
            recommendations.append("优先修复或评估阻断缺陷，复测通过后关闭")
        if int(qual_s.get("invalid") or 0) > 0:
            blockers.append(f"用例质检存在 {qual_s['invalid']} 条硬性缺陷（如非整数 400 仍传整数或包裹路径错误）")
            recommendations.append("运行 case_review / triage-heal 修正无效用例")

        if int(diff_s.get("recentBreakingCount") or 0) > 0:
            warnings.append(f"近期 OpenAPI 文档包含 {diff_s['recentBreakingCount']} 处破坏性变更")
            recommendations.append("回归受破坏性变更影响的关联接口用例")
        if int(cov_s.get("totalEndpoints") or 0) > 0 and float(cov_s.get("coverageRate") or 0) < 60.0:
            warnings.append(f"接口覆盖率偏低（{cov_s.get('coverageRate')}%）")
            recommendations.append("调用 case-gen-gate 闭环图补充未覆盖接口与错误码")
        if int(qual_s.get("unverified") or 0) > 0:
            warnings.append(f"存在 {qual_s['unverified']} 条无业务断言用例")
        if not env_s.get("hasBaseUrl"):
            warnings.append("活跃环境尚未配置 Base URL")

        decision = "no_go" if blockers else ("warn" if warnings else "go")
        return {
            "decision": decision,
            "blockers": blockers,
            "warnings": warnings,
            "recommendations": recommendations,
            "graph_trace": [{
                "node": "decide_gate",
                "status": decision,
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"门禁结论：{decision.upper()}（阻断 {len(blockers)} 项，告警 {len(warnings)} 项）",
            }],
        }

    graph = StateGraph(ReleaseGateState)
    graph.add_node("start", node_start)
    graph.add_node("check_spec_diff", node_check_spec_diff)
    graph.add_node("check_coverage", node_check_coverage)
    graph.add_node("check_case_quality", node_check_case_quality)
    graph.add_node("check_env", node_check_env)
    graph.add_node("decide_gate", node_decide_gate)

    graph.set_entry_point("start")
    # Parallel fan-out
    for branch in ("check_spec_diff", "check_coverage", "check_case_quality", "check_env"):
        graph.add_edge("start", branch)
        graph.add_edge(branch, "decide_gate")
    graph.add_edge("decide_gate", END)

    return graph.compile()


def run_release_gate_graph(*, project_id: str, user_id: str | None = None) -> dict[str, Any]:
    app = build_release_gate_graph()
    final = app.invoke({"project_id": project_id, "user_id": user_id, "graph_trace": []})
    return {
        "framework": "langgraph",
        "skill": "release-regression-gate",
        "decision": final.get("decision") or "warn",
        "blockers": final.get("blockers") or [],
        "warnings": final.get("warnings") or [],
        "recommendations": final.get("recommendations") or [],
        "summary": {
            "specDiff": final.get("spec_diff_summary") or {},
            "coverage": final.get("coverage_summary") or {},
            "quality": final.get("quality_summary") or {},
            "env": final.get("env_summary") or {},
        },
        "graphTrace": final.get("graph_trace") or [],
    }

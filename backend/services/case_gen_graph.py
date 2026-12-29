"""LangGraph StateGraph for `case-design-with-rules` + `case-quality-and-coverage`.

Flow:
  load_context -> generate_draft -> score_gate -> (conditional)
                                                    ├─ score < threshold & attempts left -> rewrite_draft -> score_gate
                                                    └─ score >= threshold | max_attempts -> finalize -> END
"""
from __future__ import annotations

import time
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from ..runtime import rt
from .knowledge import search_doc_chunks
from .openapi import decode_endpoint, positive_status
from .quality import audit_cases_quality, score_candidate_case


class CaseGenState(TypedDict, total=False):
    project_id: str
    endpoint_id: str
    goal: str
    threshold: float
    max_attempts: int

    # Working state
    attempt: int
    endpoint: dict[str, Any]
    doc_snippets: list[dict[str, Any]]
    candidate: dict[str, Any]
    score_result: dict[str, Any]
    history: list[dict[str, Any]]
    audit_report: dict[str, Any]
    graph_trace: list[dict[str, Any]]


def _append_trace(state: CaseGenState, node: str, status: str, started: float, summary: str) -> list[dict[str, Any]]:
    trace = list(state.get("graph_trace") or [])
    trace.append({
        "node": node,
        "status": status,
        "durationMs": int((time.perf_counter() - started) * 1000),
        "summary": summary,
    })
    return trace


def _extract_data_leaf_field(endpoint: dict[str, Any], status: int) -> str | None:
    responses = endpoint.get("responses") or {}
    resp = responses.get(str(status)) or responses.get("200") or responses.get("201") or {}
    content = (resp.get("content") or {}).get("application/json") or {}
    schema = content.get("schema") or {}
    props = schema.get("properties") or {}
    data_schema = props.get("data") or {}
    data_props = data_schema.get("properties") or {}
    if data_props:
        first_key = next(iter(data_props.keys()))
        return f"$.data.{first_key}"
    return None


def build_case_gen_gate_graph():
    """Compile the generate -> score_gate -> rewrite LangGraph StateGraph."""

    def node_load_context(state: CaseGenState) -> CaseGenState:
        t0 = time.perf_counter()
        ep: dict[str, Any] = {}
        doc_hits: list[dict[str, Any]] = []
        with rt.db() as conn:
            row = conn.execute(
                "SELECT * FROM endpoints WHERE id=? AND project_id=?",
                (state["endpoint_id"], state["project_id"]),
            ).fetchone()
            if not row:
                raise ValueError(f"未找到接口：{state['endpoint_id']}")
            ep = decode_endpoint(row)
            q = f"{ep.get('summary', '')} {ep.get('path', '')} {state.get('goal', '')}".strip()
            doc_hits = search_doc_chunks(conn, state["project_id"], q, limit=3)

        return {
            "endpoint": ep,
            "doc_snippets": doc_hits,
            "attempt": 0,
            "history": [],
            "graph_trace": _append_trace(
                state, "load_context", "ok", t0,
                f"加载接口 {ep.get('method')} {ep.get('path')}，命中 {len(doc_hits)} 条项目 PRD 分块",
            ),
        }

    def node_generate_draft(state: CaseGenState) -> CaseGenState:
        t0 = time.perf_counter()
        ep = state["endpoint"]
        status = positive_status(ep) or 200
        # Intentionally start with a minimal HTTP-only draft if none was provided,
        # so the deterministic score_gate reliably catches missing business assertions
        # and triggers the self-improving rewrite loop.
        candidate: dict[str, Any] = {
            "id": f"draft-{ep['id'][:8]}",
            "endpointId": ep["id"],
            "name": (state.get("goal") or f"{ep.get('summary') or ep['path']} 正向场景").strip(),
            "method": ep["method"],
            "path": ep["path"],
            "expectedStatus": status,
            "assertions": [],
        }
        return {
            "attempt": 1,
            "candidate": candidate,
            "graph_trace": _append_trace(
                state, "generate_draft", "ok", t0, f"生成第 1 版候选用例（预期 HTTP {status}，{len(candidate['assertions'])} 条断言）"
            ),
        }

    def node_score_gate(state: CaseGenState) -> CaseGenState:
        t0 = time.perf_counter()
        threshold = float(state.get("threshold") or 0.90)
        scored = score_candidate_case(state["candidate"], endpoint=state["endpoint"], threshold=threshold)
        history = list(state.get("history") or [])
        history.append({
            "attempt": state.get("attempt", 1),
            "score": scored["score"],
            "accepted": scored["accepted"],
            "assertionCount": len(state["candidate"].get("assertions") or []),
            "reasons": scored.get("reasons") or [],
        })
        status = "passed" if scored["accepted"] else "rejected"
        return {
            "score_result": scored,
            "history": history,
            "graph_trace": _append_trace(
                state, "score_gate", status, t0,
                f"第 {state.get('attempt', 1)} 次评分：{scored['score']} / 门槛 {threshold} → {'通过' if scored['accepted'] else '打回重写'}",
            ),
        }

    def node_rewrite_draft(state: CaseGenState) -> CaseGenState:
        t0 = time.perf_counter()
        ep = state["endpoint"]
        attempt = int(state.get("attempt") or 1) + 1
        candidate = dict(state["candidate"])
        assertions = [dict(a) for a in (candidate.get("assertions") or [])]
        existing_targets = {str(a.get("target") or "") for a in assertions}

        # Rewrite step 1: always add business code assertion if missing
        added: list[str] = []
        if "$.code" not in existing_targets:
            assertions.append({"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": 0})
            added.append("$.code == 0")

        # Rewrite step 2: fix root wrapper mismatch ($.city -> $.data.city) or add $.data.* existence check
        fixed_targets = []
        for a in assertions:
            tgt = str(a.get("target") or "")
            if tgt.startswith("$.") and not tgt.startswith("$.data.") and tgt not in {"$.code", "$.message"}:
                a["target"] = "$.data." + tgt[2:]
                fixed_targets.append(f"{tgt}→{a['target']}")

        has_data_field = any(
            str(a.get("target") or "").startswith("$.data.") for a in assertions
        )
        if not has_data_field:
            leaf = _extract_data_leaf_field(ep, int(candidate.get("expectedStatus") or 200)) or "$.data"
            assertions.append({"type": "jsonpath", "target": leaf, "operator": "exists", "expected": True})
            added.append(f"{leaf} exists")

        candidate["assertions"] = assertions
        detail_msg = "、".join([*added, *fixed_targets]) or "补强业务断言"
        return {
            "attempt": attempt,
            "candidate": candidate,
            "graph_trace": _append_trace(
                state, "rewrite_draft", "ok", t0, f"第 {attempt} 版重写完成（补齐：{detail_msg}）"
            ),
        }

    def node_finalize(state: CaseGenState) -> CaseGenState:
        t0 = time.perf_counter()
        ep = state["endpoint"]
        audit = audit_cases_quality([state["candidate"]], {ep["id"]: ep})
        score_res = state.get("score_result") or {}
        return {
            "audit_report": audit,
            "graph_trace": _append_trace(
                state, "finalize", "ok", t0,
                f"最终得分 {score_res.get('score')}（{'可入库' if score_res.get('accepted') else '仍低于门槛'}），质检结果 {audit['summary']}",
            ),
        }

    def route_after_score(state: CaseGenState) -> Literal["rewrite_draft", "finalize"]:
        scored = state.get("score_result") or {}
        attempt = int(state.get("attempt") or 1)
        max_attempts = max(1, int(state.get("max_attempts") or 3))
        if not scored.get("accepted") and attempt < max_attempts:
            return "rewrite_draft"
        return "finalize"

    graph = StateGraph(CaseGenState)
    graph.add_node("load_context", node_load_context)
    graph.add_node("generate_draft", node_generate_draft)
    graph.add_node("score_gate", node_score_gate)
    graph.add_node("rewrite_draft", node_rewrite_draft)
    graph.add_node("finalize", node_finalize)

    graph.set_entry_point("load_context")
    graph.add_edge("load_context", "generate_draft")
    graph.add_edge("generate_draft", "score_gate")
    graph.add_conditional_edges("score_gate", route_after_score, {"rewrite_draft": "rewrite_draft", "finalize": "finalize"})
    graph.add_edge("rewrite_draft", "score_gate")
    graph.add_edge("finalize", END)
    return graph.compile()


def run_case_gen_gate_graph(
    *,
    project_id: str,
    endpoint_id: str,
    goal: str = "",
    threshold: float = 0.90,
    max_attempts: int = 3,
) -> dict[str, Any]:
    app = build_case_gen_gate_graph()
    final = app.invoke({
        "project_id": project_id,
        "endpoint_id": endpoint_id,
        "goal": goal,
        "threshold": threshold,
        "max_attempts": max(1, min(4, max_attempts)),
        "graph_trace": [],
    })
    return {
        "framework": "langgraph",
        "skill": "case-design-with-rules+case-quality-and-coverage",
        "candidate": final.get("candidate"),
        "score": final.get("score_result"),
        "accepted": bool((final.get("score_result") or {}).get("accepted")),
        "attempts": final.get("attempt") or 1,
        "history": final.get("history") or [],
        "audit": final.get("audit_report"),
        "docContextCount": len(final.get("doc_snippets") or []),
        "graphTrace": final.get("graph_trace") or [],
    }

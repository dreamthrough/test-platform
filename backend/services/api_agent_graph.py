"""LangGraph StateGraph orchestration for the API Test Agent ReAct tool loop.

Flow:
  load_context -> reason -> (conditional)
                              ├─ call_tool (read-only & step < max_steps) -> execute_tool -> reason
                              ├─ propose_tool (write/execute requires human confirm) -> finalize -> END
                              └─ reply / max_steps reached -> finalize -> END
"""
from __future__ import annotations

import json
import time
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from ..agent_tools import ToolContext, ToolError, export_tools, get_tool, invoke_tool
from ..runtime import rt
from ..services.usage import record_llm_usage


class ApiAgentState(TypedDict, total=False):
    project_id: str
    user_id: str
    goal: str
    llm_config: Any
    complete_fn: Any
    max_steps: int

    # Working state
    step: int
    available_tools: list[dict[str, Any]]
    memories: list[str]
    tool_trace: list[dict[str, Any]]
    tool_results: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    next_action: dict[str, Any]
    reply: str
    graph_trace: list[dict[str, Any]]


def _append_trace(state: ApiAgentState, node: str, status: str, started: float, summary: str) -> list[dict[str, Any]]:
    trace = list(state.get("graph_trace") or [])
    trace.append({
        "node": node,
        "status": status,
        "durationMs": int((time.perf_counter() - started) * 1000),
        "summary": summary,
    })
    return trace


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return {"type": "reply", "text": text or "已分析完成。"}


def build_api_agent_graph():
    """Compile the API Test Agent LangGraph StateGraph."""

    def node_load_context(state: ApiAgentState) -> ApiAgentState:
        t0 = time.perf_counter()
        pid = state["project_id"]
        tools = export_tools("generic")
        memories: list[str] = []
        with rt.db() as conn:
            rows = conn.execute(
                "SELECT content FROM agent_memories WHERE scope=? ORDER BY updated_at DESC LIMIT 12",
                (f"project:{pid}",),
            ).fetchall()
            memories = [r["content"] for r in rows]
        return {
            "available_tools": tools,
            "memories": memories,
            "step": 0,
            "tool_trace": list(state.get("tool_trace") or []),
            "tool_results": list(state.get("tool_results") or []),
            "pending_tool_calls": list(state.get("pending_tool_calls") or []),
            "graph_trace": _append_trace(
                state, "load_context", "ok", t0, f"加载 {len(tools)} 个注册工具与 {len(memories)} 条项目记忆"
            ),
        }

    def node_reason(state: ApiAgentState) -> ApiAgentState:
        t0 = time.perf_counter()
        step = int(state.get("step") or 0) + 1
        complete_fn = state.get("complete_fn")
        llm_config = state.get("llm_config")
        if complete_fn is None or llm_config is None:
            return {
                "step": step,
                "next_action": {"type": "reply", "text": "未配置可用的大模型，请在「接入 AI」中配置后使用 LangGraph 多步推理。"},
                "graph_trace": _append_trace(state, "reason", "fallback", t0, "未配置 LLM，直接返回提示"),
            }

        compact_tools = [
            {"name": t["name"], "risk": t["risk"], "description": t["description"][:90]}
            for t in (state.get("available_tools") or [])
        ]
        prompt = json.dumps({
            "role": "api_test_agent_langgraph",
            "goal": state["goal"],
            "step": step,
            "maxSteps": state.get("max_steps", 5),
            "projectMemories": state.get("memories") or [],
            "availableTools": compact_tools,
            "toolResults": state.get("tool_results") or [],
            "protocol": {
                "call_tool": {"type": "call_tool", "toolName": "read-only tool", "toolArgs": {}},
                "propose_tool": {"type": "propose_tool", "toolName": "write/execute tool", "toolArgs": {}, "reason": "说明", "text": "给用户的建议"},
                "reply": {"type": "reply", "text": "最终结论"},
            },
        }, ensure_ascii=False)

        raw = ""
        ok = False
        try:
            raw = str(complete_fn(llm_config, prompt) or "")
            action = _parse_json_object(raw)
            ok = True
        except Exception as exc:
            action = {"type": "reply", "text": f"模型调用失败：{exc}"}
        finally:
            model_name = getattr(llm_config, "model", None) or (llm_config.get("model", "") if isinstance(llm_config, dict) else "api-agent")
            record_llm_usage(
                project_id=state["project_id"],
                model=model_name,
                stage="langgraph_reason",
                prompt_chars=len(prompt),
                completion_chars=len(raw),
                latency_ms=int((time.perf_counter() - t0) * 1000),
                ok=ok,
            )

        act_type = str(action.get("type") or "reply")
        return {
            "step": step,
            "next_action": action,
            "graph_trace": _append_trace(state, "reason", "ok" if ok else "error", t0, f"第 {step} 步决策：{act_type}"),
        }

    def node_execute_tool(state: ApiAgentState) -> ApiAgentState:
        t0 = time.perf_counter()
        action = state.get("next_action") or {}
        tool_name = str(action.get("toolName") or "")
        tool_args = action.get("toolArgs") if isinstance(action.get("toolArgs"), dict) else {}
        spec = get_tool(tool_name)
        trace = list(state.get("tool_trace") or [])
        results = list(state.get("tool_results") or [])
        pending = list(state.get("pending_tool_calls") or [])

        if not spec:
            trace.append({"tool": tool_name, "ok": False, "error": "tool_not_found"})
            results.append({"tool": tool_name, "error": f"未找到工具：{tool_name}"})
            return {
                "tool_trace": trace,
                "tool_results": results,
                "graph_trace": _append_trace(state, "execute_tool", "error", t0, f"工具不存在：{tool_name}"),
            }

        if spec.risk != "read":
            pending.append({
                "tool": tool_name,
                "risk": spec.risk,
                "arguments": tool_args,
                "reason": str(action.get("reason") or "需人工确认后执行"),
            })
            return {
                "pending_tool_calls": pending,
                "reply": str(action.get("text") or f"已生成待确认工具调用：{tool_name}"),
                "next_action": {"type": "reply", "text": str(action.get("text") or f"已生成待确认工具调用：{tool_name}")},
                "graph_trace": _append_trace(state, "execute_tool", "confirm_required", t0, f"拦截写操作 {tool_name} 转人工确认"),
            }

        ctx = ToolContext(project_id=state["project_id"], user_id=state["user_id"], allow_write=False, allow_execute=False)
        try:
            out = invoke_tool(tool_name, tool_args, ctx)
            trace.append({"tool": tool_name, "ok": True, "risk": spec.risk})
            results.append({"tool": tool_name, "result": out})
            status = "ok"
            summary = f"调用只读工具 {tool_name} 成功"
        except ToolError as exc:
            trace.append({"tool": tool_name, "ok": False, "error": exc.code})
            results.append({"tool": tool_name, "error": exc.message})
            status = "error"
            summary = f"调用 {tool_name} 失败：{exc.code}"

        return {
            "tool_trace": trace,
            "tool_results": results,
            "graph_trace": _append_trace(state, "execute_tool", status, t0, summary),
        }

    def node_finalize(state: ApiAgentState) -> ApiAgentState:
        t0 = time.perf_counter()
        action = state.get("next_action") or {}
        pending = list(state.get("pending_tool_calls") or [])
        if action.get("type") == "propose_tool":
            pending.append({
                "tool": str(action.get("toolName") or ""),
                "arguments": action.get("toolArgs") if isinstance(action.get("toolArgs"), dict) else {},
                "reason": str(action.get("reason") or "Agent 建议执行此操作"),
            })
        reply = str(state.get("reply") or action.get("text") or "已完成分析。")
        return {
            "reply": reply,
            "pending_tool_calls": pending,
            "graph_trace": _append_trace(
                state, "finalize", "ok", t0, f"输出结论（{len(state.get('tool_trace') or [])} 次工具调用，{len(pending)} 项待确认）"
            ),
        }

    def route_after_reason(state: ApiAgentState) -> Literal["execute_tool", "finalize"]:
        action = state.get("next_action") or {}
        step = int(state.get("step") or 0)
        max_steps = int(state.get("max_steps") or 5)
        if action.get("type") == "call_tool" and step < max_steps:
            return "execute_tool"
        return "finalize"

    def route_after_tool(state: ApiAgentState) -> Literal["reason", "finalize"]:
        if state.get("pending_tool_calls"):
            return "finalize"
        if int(state.get("step") or 0) >= int(state.get("max_steps") or 5):
            return "finalize"
        return "reason"

    graph = StateGraph(ApiAgentState)
    graph.add_node("load_context", node_load_context)
    graph.add_node("reason", node_reason)
    graph.add_node("execute_tool", node_execute_tool)
    graph.add_node("finalize", node_finalize)

    graph.set_entry_point("load_context")
    graph.add_edge("load_context", "reason")
    graph.add_conditional_edges("reason", route_after_reason, {"execute_tool": "execute_tool", "finalize": "finalize"})
    graph.add_conditional_edges("execute_tool", route_after_tool, {"reason": "reason", "finalize": "finalize"})
    graph.add_edge("finalize", END)

    return graph.compile()


def run_api_agent_graph(
    *,
    project_id: str,
    user_id: str,
    goal: str,
    llm_config: Any = None,
    complete_fn: Any = None,
    max_steps: int = 5,
) -> dict[str, Any]:
    """Run the compiled API Test Agent LangGraph ReAct loop."""
    app = build_api_agent_graph()
    final_state = app.invoke({
        "project_id": project_id,
        "user_id": user_id,
        "goal": goal,
        "llm_config": llm_config,
        "complete_fn": complete_fn,
        "max_steps": max(1, min(8, max_steps)),
        "graph_trace": [],
    })
    return {
        "framework": "langgraph",
        "reply": final_state.get("reply") or "",
        "toolTrace": final_state.get("tool_trace") or [],
        "pendingToolCalls": final_state.get("pending_tool_calls") or [],
        "graphTrace": final_state.get("graph_trace") or [],
    }

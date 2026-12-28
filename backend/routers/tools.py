"""HTTP endpoints for discovering and invoking registered Agent Tools."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..agent_tools import RiskLevel, ToolContext, ToolError, export_tools, get_tool, invoke_tool
from ..security import AuthContext, require_project

router = APIRouter()


class ToolInvokeRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    confirm: bool = False


@router.get("/api/agent/tools")
def list_agent_tools(
    format: Literal["generic", "openai", "anthropic", "mcp"] = "generic",
    domain: str | None = None,
    risk: RiskLevel | None = None,
    _auth: AuthContext = require_project("viewer", token_scope="read"),
):
    """Export registered Agent Tools in generic, OpenAI, Anthropic, or MCP format."""
    items = export_tools(format, domain=domain, risk=risk)
    return {"format": format, "count": len(items), "items": items}


@router.post("/api/agent/tools/{tool_name}/invoke")
def invoke_agent_tool(
    tool_name: str,
    body: ToolInvokeRequest,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    """Invoke a registered Agent Tool with project scoping, RBAC checks, and secret redaction."""
    spec = get_tool(tool_name)
    if not spec:
        raise HTTPException(404, f"未找到工具：{tool_name}")

    role = (auth.project_role or "viewer").lower()
    role_rank = {"viewer": 1, "dev": 2, "qa": 3, "owner": 4, "admin": 4}.get(role, 1)
    can_execute = role_rank >= 2
    can_write = role_rank >= 3

    ctx = ToolContext(
        project_id=auth.project_id,
        user_id=auth.user_id,
        allow_write=can_write,
        allow_execute=can_execute,
        confirmed=bool(body.confirm),
    )
    try:
        result = invoke_tool(tool_name, body.arguments, ctx)
    except ToolError as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message}) from None
    return {"tool": tool_name, "risk": spec.risk, "result": result}


@router.get("/api/analytics/llm-usage")
def get_llm_usage_analytics(
    limit: int = 200,
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    """Return project-scoped LLM call counts, estimated tokens, latency, and success rate."""
    from ..runtime import rt
    from ..services.usage import summarize_llm_usage

    capped = max(1, min(1000, limit))
    with rt.db() as conn:
        return summarize_llm_usage(conn, auth.project_id, limit=capped)


@router.get("/api/analytics/overview")
def get_quality_overview_analytics(
    auth: AuthContext = require_project("viewer", token_scope="read"),
):
    """Unified quality, knowledge base, LLM usage, and job queue monitoring snapshot."""
    from ..runtime import rt
    from ..services.usage import summarize_llm_usage

    pid = auth.project_id
    with rt.db() as conn:
        llm = summarize_llm_usage(conn, pid, limit=200)

        defect_rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM defects WHERE project_id=? GROUP BY status",
            (pid,),
        ).fetchall()
        by_status = {r["status"]: int(r["cnt"]) for r in defect_rows}
        defect_total = sum(by_status.values())
        defect_open = sum(v for k, v in by_status.items() if k in {"open", "confirmed", "in_progress"})

        doc_count = int(conn.execute("SELECT COUNT(*) FROM project_docs WHERE project_id=?", (pid,)).fetchone()[0])
        chunk_count = int(conn.execute("SELECT COUNT(*) FROM project_doc_chunks WHERE project_id=?", (pid,)).fetchone()[0])

        job_rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM job_queue WHERE project_id=? GROUP BY status",
            (pid,),
        ).fetchall()
        jobs_by_status = {r["status"]: int(r["cnt"]) for r in job_rows}

    return {
        "defects": {"total": defect_total, "open": defect_open, "byStatus": by_status},
        "knowledge": {"docCount": doc_count, "chunkCount": chunk_count},
        "llmUsage": llm,
        "jobs": {
            "queued": jobs_by_status.get("queued", 0),
            "running": jobs_by_status.get("running", 0),
            "failed": jobs_by_status.get("failed", 0),
            "done": jobs_by_status.get("done", 0) + jobs_by_status.get("completed", 0),
        },
    }


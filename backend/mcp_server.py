"""Zero-dependency MCP (Model Context Protocol) JSON-RPC 2.0 server over stdio.

Usage:
  python -m backend.mcp_server --project default
  python -m backend.mcp_server --project default --allow-write --allow-execute

Configure in Claude Code / Codex / Cursor / Antigravity MCP settings to expose
all registered API Test Agent tools directly to external coding agents.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .agent_tools import ToolContext, ToolError, export_tools, invoke_tool
from .main import init_db

SERVER_NAME = "api-test-agent"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"


def handle_mcp_request(request: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
    """Process one MCP JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
    msg_id = request.get("id")
    method = request.get("method", "")
    params = request.get("params") if isinstance(request.get("params"), dict) else {}

    # Notifications have no id and expect no reply.
    if msg_id is None and method.startswith("notifications/"):
        return None

    def ok(result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok({
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": export_tools("mcp")})
    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if not tool_name:
            return err(-32602, "Missing tool name")
        # In MCP calls, write confirmation is governed by the explicit `confirm` argument
        # or caller-configured session flags.
        call_confirm = bool(arguments.pop("confirm", False)) if "confirm" in arguments else ctx.confirmed
        call_ctx = ToolContext(
            project_id=ctx.project_id,
            user_id=ctx.user_id,
            allow_write=ctx.allow_write,
            allow_execute=ctx.allow_execute,
            confirmed=call_confirm,
        )
        try:
            payload = invoke_tool(tool_name, arguments, call_ctx)
            return ok({
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                "isError": False,
            })
        except ToolError as exc:
            return ok({
                "content": [{"type": "text", "text": json.dumps({"error": exc.code, "message": exc.message}, ensure_ascii=False)}],
                "isError": True,
            })
        except Exception as exc:
            return ok({
                "content": [{"type": "text", "text": json.dumps({"error": "internal_error", "message": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            })

    return err(-32601, f"Method not found: {method}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="API Test Agent MCP stdio server")
    parser.add_argument("--project", default="default", help="Target project ID (default: default)")
    parser.add_argument("--user", default="mcp-agent", help="Actor user ID recorded on writes")
    parser.add_argument("--allow-write", action="store_true", help="Enable write tools (e.g. case_update, memory_save)")
    parser.add_argument("--allow-execute", action="store_true", help="Enable execute tools (e.g. env_health_check)")
    parser.add_argument("--auto-confirm", action="store_true", help="Auto-confirm tools flagged requires_confirmation")
    args = parser.parse_args(argv)

    init_db()
    ctx = ToolContext(
        project_id=args.project,
        user_id=args.user,
        allow_write=args.allow_write,
        allow_execute=args.allow_execute,
        confirmed=args.auto_confirm,
    )

    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = handle_mcp_request(req, ctx)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

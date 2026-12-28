"""Unified Tool Registry for internal Agent loops, HTTP APIs, and MCP stdio servers."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from pydantic import BaseModel, ValidationError

RiskLevel = Literal["read", "write", "execute", "destructive"]

SENSITIVE_KEYS = (
    "password", "passwd", "token", "secret", "authorization",
    "api_key", "apikey", "cookie", "credential", "signature", "webhook",
)


def redact_tool_output(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact sensitive keys so tool results never leak secrets."""
    if depth > 6:
        return "..."
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if any(marker in key_str.lower() for marker in SENSITIVE_KEYS):
                cleaned[key_str] = "[已脱敏]"
            else:
                cleaned[key_str] = redact_tool_output(v, depth=depth + 1)
        return cleaned
    if isinstance(value, list):
        return [redact_tool_output(item, depth=depth + 1) for item in value]
    return value


@dataclass
class ToolContext:
    project_id: str = "default"
    user_id: str = "local-admin"
    allow_write: bool = False
    allow_execute: bool = False
    confirmed: bool = False


class ToolError(Exception):
    def __init__(self, code: str, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class ToolSpec:
    name: str
    description: str
    domain: str
    risk: RiskLevel
    args_model: type[BaseModel]
    handler: Callable[[BaseModel, ToolContext], dict[str, Any]]
    requires_confirmation: bool = False
    tags: list[str] = field(default_factory=list)

    def json_schema(self) -> dict[str, Any]:
        schema = self.args_model.model_json_schema()
        schema.pop("title", None)
        return schema

    def to_generic(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "domain": self.domain,
            "risk": self.risk,
            "requiresConfirmation": self.requires_confirmation,
            "tags": self.tags,
            "parameters": self.json_schema(),
        }

    def to_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.json_schema(),
            },
        }

    def to_anthropic(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.json_schema(),
        }

    def to_mcp(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.json_schema(),
        }


_TOOLS: dict[str, ToolSpec] = {}


def register_tool(
    *,
    name: str,
    description: str,
    domain: str,
    risk: RiskLevel = "read",
    args_model: type[BaseModel],
    requires_confirmation: bool = False,
    tags: list[str] | None = None,
) -> Callable[[Callable[[BaseModel, ToolContext], dict[str, Any]]], Callable[[BaseModel, ToolContext], dict[str, Any]]]:
    def decorator(fn: Callable[[BaseModel, ToolContext], dict[str, Any]]):
        _TOOLS[name] = ToolSpec(
            name=name,
            description=description,
            domain=domain,
            risk=risk,
            args_model=args_model,
            handler=fn,
            requires_confirmation=requires_confirmation,
            tags=list(tags or []),
        )
        return fn

    return decorator


def get_tool(name: str) -> ToolSpec | None:
    return _TOOLS.get(name)


def list_tools(
    *,
    domain: str | None = None,
    risk: RiskLevel | None = None,
) -> list[ToolSpec]:
    items = list(_TOOLS.values())
    if domain:
        items = [t for t in items if t.domain == domain]
    if risk:
        items = [t for t in items if t.risk == risk]
    return sorted(items, key=lambda t: (t.domain, t.name))


def export_tools(
    fmt: Literal["generic", "openai", "anthropic", "mcp"] = "generic",
    *,
    domain: str | None = None,
    risk: RiskLevel | None = None,
) -> list[dict[str, Any]]:
    specs = list_tools(domain=domain, risk=risk)
    if fmt == "openai":
        return [t.to_openai() for t in specs]
    if fmt == "anthropic":
        return [t.to_anthropic() for t in specs]
    if fmt == "mcp":
        return [t.to_mcp() for t in specs]
    return [t.to_generic() for t in specs]


def invoke_tool(
    name: str,
    raw_args: dict[str, Any] | None,
    ctx: ToolContext,
) -> dict[str, Any]:
    spec = _TOOLS.get(name)
    if not spec:
        raise ToolError("tool_not_found", f"未找到工具：{name}", status_code=404)

    if spec.risk in ("write", "destructive") and not ctx.allow_write:
        raise ToolError("permission_denied", f"当前会话为只读模式，不允许调用写入工具：{name}", status_code=403)
    if spec.risk == "execute" and not ctx.allow_execute:
        raise ToolError("permission_denied", f"当前会话未启用执行权限，不允许调用：{name}", status_code=403)
    if spec.requires_confirmation and not ctx.confirmed:
        raise ToolError("confirmation_required", f"工具 {name} 需要人工确认（confirm=true）后再执行", status_code=409)

    try:
        parsed = spec.args_model.model_validate(raw_args or {})
    except ValidationError as exc:
        raise ToolError("invalid_arguments", f"工具参数校验失败：{exc.errors()[0].get('msg', '格式错误')}", status_code=422) from None

    result = spec.handler(parsed, ctx)
    return redact_tool_output(result)

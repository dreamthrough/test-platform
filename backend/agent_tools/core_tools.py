"""Core Phase 1 Agent Tools backed directly by API Test Agent domain services."""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..project_agent import _diagnose_failed_assertion
from ..project_memory import active_project_memory, load_project_memories
from ..pytest_harness.assertions import validate_assertions_payload
from ..routers.cases import case_wire
from ..routers.environments import _probe_environment_gateway, _project_health_candidates, environment_wire
from ..routers.workspace_state import _memory_to_rule, load_project_spec_rules
from ..runtime import rt
from ..services.openapi import decode_endpoint, documented_error_scenarios, security_schemes_from_document
from ..services.quality import build_run_receipt, cluster_run_failures
from .registry import ToolContext, ToolError, register_tool


# ---------------------------------------------------------------------------
# 1. Endpoints
# ---------------------------------------------------------------------------

class EndpointSearchArgs(BaseModel):
    query: str = Field(default="", description="按接口路径、名称或标签关键字筛选")
    method: str | None = Field(default=None, description="按 HTTP 方法筛选，如 GET/POST/DELETE")
    limit: int = Field(default=20, ge=1, le=50, description="返回数量上限")


@register_tool(
    name="endpoint_search",
    description="搜索当前项目已导入的 OpenAPI 接口列表（返回 ID、方法、路径、摘要、标签与鉴权方案名）。",
    domain="endpoints",
    risk="read",
    args_model=EndpointSearchArgs,
    tags=["openapi", "read"],
)
def _endpoint_search(args: EndpointSearchArgs, ctx: ToolContext) -> dict[str, Any]:
    q = (args.query or "").strip().lower()
    m = (args.method or "").strip().upper()
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT id, spec_id, method, path, summary, tags_json, security_json FROM endpoints WHERE project_id=? ORDER BY path, method",
            (ctx.project_id,),
        ).fetchall()
    items = []
    for row in rows:
        if m and row["method"].upper() != m:
            continue
        tags = json.loads(row["tags_json"] or "[]")
        hay = f"{row['method']} {row['path']} {row['summary']} {' '.join(tags)}".lower()
        if q and q not in hay:
            continue
        items.append({
            "id": row["id"],
            "specId": row["spec_id"],
            "method": row["method"],
            "path": row["path"],
            "summary": row["summary"],
            "tags": tags,
            "security": json.loads(row["security_json"] or "[]"),
        })
        if len(items) >= args.limit:
            break
    return {"totalMatched": len(items), "items": items}


class EndpointGetArgs(BaseModel):
    endpointId: str = Field(min_length=1, description="接口 ID（可从 endpoint_search 获取）")


@register_tool(
    name="endpoint_get",
    description="获取单个接口的完整 OpenAPI 定义、参数约束、请求体 Schema、鉴权方案以及结构化错误码表。",
    domain="endpoints",
    risk="read",
    args_model=EndpointGetArgs,
    tags=["openapi", "read"],
)
def _endpoint_get(args: EndpointGetArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            "SELECT * FROM endpoints WHERE id=? AND project_id=?",
            (args.endpointId, ctx.project_id),
        ).fetchone()
        if not row:
            raise ToolError("not_found", f"接口不存在：{args.endpointId}", status_code=404)
        spec_row = conn.execute("SELECT raw_json FROM specs WHERE id=?", (row["spec_id"],)).fetchone()
        schemes = security_schemes_from_document(json.loads(spec_row["raw_json"])) if spec_row else {}
    ep = decode_endpoint(row, schemes)
    return {
        "endpoint": ep,
        "documentedErrorScenarios": documented_error_scenarios(ep),
    }


# ---------------------------------------------------------------------------
# 2. Test Cases
# ---------------------------------------------------------------------------

class CaseSearchArgs(BaseModel):
    query: str = Field(default="", description="按用例名称或接口路径模糊筛选")
    endpointId: str | None = Field(default=None, description="按关联接口 ID 筛选")
    category: str | None = Field(default=None, description="按分类筛选：正向场景/参数校验/权限校验/异常处理")
    limit: int = Field(default=20, ge=1, le=100, description="返回数量上限")


@register_tool(
    name="case_search",
    description="搜索当前项目的测试用例列表（返回用例 ID、名称、分类、方法、路径、预期状态码与启用状态）。",
    domain="cases",
    risk="read",
    args_model=CaseSearchArgs,
    tags=["cases", "read"],
)
def _case_search(args: CaseSearchArgs, ctx: ToolContext) -> dict[str, Any]:
    q = (args.query or "").strip().lower()
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT id, name, category, endpoint_id, method, path, expected_status, enabled, auth_override FROM cases WHERE project_id=? ORDER BY updated_at DESC, name",
            (ctx.project_id,),
        ).fetchall()
    items = []
    for row in rows:
        if args.endpointId and row["endpoint_id"] != args.endpointId:
            continue
        if args.category and row["category"] != args.category:
            continue
        if q and q not in f"{row['id']} {row['name']} {row['path']}".lower():
            continue
        items.append({
            "id": row["id"],
            "name": row["name"],
            "category": row["category"],
            "endpointId": row["endpoint_id"] or "",
            "method": row["method"],
            "path": row["path"],
            "expectedStatus": row["expected_status"],
            "enabled": bool(row["enabled"]),
            "authOverride": row["auth_override"],
        })
        if len(items) >= args.limit:
            break
    return {"totalMatched": len(items), "items": items}


class CaseGetArgs(BaseModel):
    caseId: str = Field(min_length=1, description="用例 ID")


@register_tool(
    name="case_get",
    description="读取单条测试用例的完整请求参数、pathValues、body、断言规则与认证覆盖设置。",
    domain="cases",
    risk="read",
    args_model=CaseGetArgs,
    tags=["cases", "read"],
)
def _case_get(args: CaseGetArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            "SELECT * FROM cases WHERE id=? AND project_id=?",
            (args.caseId, ctx.project_id),
        ).fetchone()
    if not row:
        raise ToolError("not_found", f"测试用例不存在：{args.caseId}", status_code=404)
    return {"case": case_wire(row)}


class CaseUpdateArgs(BaseModel):
    caseId: str = Field(min_length=1, description="待修改的用例 ID")
    name: str | None = Field(default=None, description="新用例名称")
    category: str | None = Field(default=None, description="新分类")
    pathValues: dict[str, Any] | None = Field(default=None, description="路径参数字典，如 {\"coupon_id\": \"abc\"}")
    query: dict[str, Any] | None = Field(default=None, description="查询参数字典")
    headers: dict[str, Any] | None = Field(default=None, description="请求头字典")
    body: Any = Field(default=None, description="请求体 JSON 或原始字符串")
    expectedStatus: int | None = Field(default=None, ge=100, le=599, description="预期 HTTP 状态码")
    authOverride: Literal["none", "inherit"] | None = Field(default=None, description="认证覆盖：none 表示不带认证，inherit 表示跟随环境")
    assertions: list[dict[str, Any]] | None = Field(default=None, description="断言列表（规范字段为 target，兼容 path）")
    enabled: bool | None = Field(default=None, description="是否启用")


@register_tool(
    name="case_update",
    description="安全修改测试用例的请求参数、pathValues、body、断言规则或启用状态（需要 confirm=true 确认；禁止为了掩盖 Bug 而篡改预期）。",
    domain="cases",
    risk="write",
    requires_confirmation=True,
    args_model=CaseUpdateArgs,
    tags=["cases", "write", "healing"],
)
def _case_update(args: CaseUpdateArgs, ctx: ToolContext) -> dict[str, Any]:
    changes = args.model_dump(exclude_unset=True)
    case_id = changes.pop("caseId")
    if not changes:
        raise ToolError("invalid_arguments", "未提供任何待修改字段", status_code=400)
    if "assertions" in changes and changes["assertions"] is not None:
        try:
            changes["assertions"] = validate_assertions_payload(changes["assertions"])
        except ValueError as exc:
            raise ToolError("invalid_assertions", str(exc), status_code=400) from None
    if "authOverride" in changes:
        changes["authOverride"] = None if changes["authOverride"] == "inherit" else changes["authOverride"]

    col_map = {
        "name": ("name", False),
        "category": ("category", False),
        "expectedStatus": ("expected_status", False),
        "authOverride": ("auth_override", False),
        "enabled": ("enabled", False),
        "pathValues": ("path_values_json", True),
        "query": ("query_json", True),
        "headers": ("headers_json", True),
        "body": ("body_json", True),
        "assertions": ("assertions_json", True),
    }
    sets = ["updated_at=?"]
    params: list[Any] = [rt.now()]
    for key, val in changes.items():
        if key not in col_map:
            continue
        col, is_json = col_map[key]
        sets.append(f"{col}=?")
        if key == "enabled":
            params.append(1 if val else 0)
        elif is_json:
            params.append(None if (key == "body" and val is None) else json.dumps(val, ensure_ascii=False))
        else:
            params.append(val)

    with rt.db() as conn:
        exists = conn.execute(
            "SELECT id FROM cases WHERE id=? AND project_id=?", (case_id, ctx.project_id)
        ).fetchone()
        if not exists:
            raise ToolError("not_found", f"测试用例不存在：{case_id}", status_code=404)
        conn.execute(
            f"UPDATE cases SET {', '.join(sets)} WHERE id=? AND project_id=?",
            [*params, case_id, ctx.project_id],
        )
        updated = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    return {"updated": True, "changedFields": sorted(changes.keys()), "case": case_wire(updated)}


# ---------------------------------------------------------------------------
# 3. Reports / Runs
# ---------------------------------------------------------------------------

class RunListArgs(BaseModel):
    status: str | None = Field(default=None, description="按状态筛选：passed/failed/error/running/queued")
    kind: str | None = Field(default=None, description="按类型筛选：cases/flow/suite")
    limit: int = Field(default=10, ge=1, le=50, description="返回数量上限")


@register_tool(
    name="run_list",
    description="查看当前项目最近的测试报告列表（概要信息，不含大体积响应体）。",
    domain="reports",
    risk="read",
    args_model=RunListArgs,
    tags=["reports", "read"],
)
def _run_list(args: RunListArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        rows = conn.execute(
            """SELECT id, name, kind, status, case_total, pass_count, fail_count, skipped_count,
                      environment_name, started_at, finished_at
               FROM runs WHERE project_id=? ORDER BY started_at DESC, id DESC LIMIT 100""",
            (ctx.project_id,),
        ).fetchall()
    items = []
    for row in rows:
        if args.status and row["status"] != args.status:
            continue
        if args.kind and row["kind"] != args.kind:
            continue
        items.append({
            "id": row["id"],
            "name": row["name"],
            "kind": row["kind"],
            "status": row["status"],
            "caseTotal": row["case_total"],
            "passCount": row["pass_count"],
            "failCount": row["fail_count"],
            "skippedCount": row["skipped_count"],
            "environmentName": row["environment_name"],
            "startedAt": row["started_at"],
            "finishedAt": row["finished_at"],
        })
        if len(items) >= args.limit:
            break
    return {"items": items}


class RunGetArgs(BaseModel):
    runId: str = Field(min_length=1, description="测试报告 ID（12 位十六进制）")


@register_tool(
    name="run_get",
    description="读取指定测试报告的脱敏执行上下文、失败用例明细、响应预览与断言路径诊断（含 candidatePath / candidatePassed）。",
    domain="reports",
    risk="read",
    args_model=RunGetArgs,
    tags=["reports", "read", "triage"],
)
def _run_get(args: RunGetArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            "SELECT * FROM runs WHERE id=? AND project_id=?", (args.runId, ctx.project_id)
        ).fetchone()
    if not row:
        raise ToolError("not_found", f"测试报告不存在：{args.runId}", status_code=404)
    raw_results = json.loads(row["results_json"] or "[]")
    diagnosed = []
    for item in raw_results[:30]:
        if not isinstance(item, dict):
            continue
        preview = item.get("responsePreview") if isinstance(item.get("responsePreview"), dict) else {}
        entry: dict[str, Any] = {
            "id": item.get("id"),
            "name": item.get("name"),
            "method": item.get("method"),
            "path": item.get("path"),
            "outcome": item.get("outcome"),
            "expectedStatus": item.get("expectedStatus"),
            "actualStatus": item.get("actualStatus"),
            "durationMs": item.get("durationMs"),
            "message": item.get("message"),
        }
        if item.get("outcome") in ("failed", "error"):
            entry["requestDetails"] = item.get("requestDetails")
            entry["responsePreview"] = item.get("responsePreview")
            entry["fieldErrors"] = item.get("fieldErrors")
            entry["failedAssertions"] = [
                _diagnose_failed_assertion(a, preview)
                for a in (item.get("assertionResults") or [])
                if isinstance(a, dict) and not a.get("passed")
            ]
        diagnosed.append(entry)
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "status": row["status"],
        "environmentName": row["environment_name"],
        "caseTotal": row["case_total"],
        "passCount": row["pass_count"],
        "failCount": row["fail_count"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "executionContext": json.loads(row["context_json"]) if ("context_json" in row.keys() and row["context_json"]) else None,
        "receipt": build_run_receipt(raw_results, case_total=row["case_total"] or 0),
        "failureClusters": cluster_run_failures(raw_results),
        "results": diagnosed,
    }


# ---------------------------------------------------------------------------
# 4. Environments
# ---------------------------------------------------------------------------

class EmptyArgs(BaseModel):
    pass


@register_tool(
    name="env_list",
    description="列出当前项目的测试环境、激活状态、Base URL、变量名（敏感变量仅返回配置状态，不返回明文）及最近网关健康状态。",
    domain="environments",
    risk="read",
    args_model=EmptyArgs,
    tags=["environments", "read"],
)
def _env_list(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT * FROM environments WHERE project_id=? ORDER BY is_active DESC, name, id",
            (ctx.project_id,),
        ).fetchall()
        items = [environment_wire(r, conn) for r in rows]
    return {"items": items}


class EnvHealthArgs(BaseModel):
    environmentId: str = Field(min_length=1, description="目标环境 ID")


@register_tool(
    name="env_health_check",
    description="对指定测试环境的 Base URL 发起真实轻量网关连通性探测（HTTP 状态码与延迟），并更新环境健康状态。",
    domain="environments",
    risk="execute",
    args_model=EnvHealthArgs,
    tags=["environments", "execute"],
)
def _env_health_check(args: EnvHealthArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            "SELECT * FROM environments WHERE id=? AND project_id=?", (args.environmentId, ctx.project_id)
        ).fetchone()
        if not row:
            raise ToolError("not_found", f"环境不存在：{args.environmentId}", status_code=404)
        candidates = _project_health_candidates(conn, ctx.project_id)
        base_url = row["base_url"] or ""
    health = _probe_environment_gateway(base_url, candidates)
    with rt.db() as conn:
        conn.execute(
            "UPDATE environments SET health_json=? WHERE id=? AND project_id=?",
            (json.dumps(health, ensure_ascii=False), args.environmentId, ctx.project_id),
        )
    return {"environmentId": args.environmentId, "health": health}


# ---------------------------------------------------------------------------
# 5. Spec Rules & Project Memories
# ---------------------------------------------------------------------------

@register_tool(
    name="spec_rule_get",
    description="读取当前项目的测试规范（命名格式、$.data.* 响应包裹、业务码校验与数据隔离规则）。",
    domain="governance",
    risk="read",
    args_model=EmptyArgs,
    tags=["rules", "read"],
)
def _spec_rule_get(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        return load_project_spec_rules(conn, ctx.project_id)


@register_tool(
    name="spec_rule_sync_memories",
    description="将当前项目已沉淀的 Agent 记忆自动去重同步为项目测试规范。",
    domain="governance",
    risk="write",
    args_model=EmptyArgs,
    tags=["rules", "memory", "write"],
)
def _spec_rule_sync_memories(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    memories = load_project_memories(rt, ctx.project_id)
    with rt.db() as conn:
        current = load_project_spec_rules(conn, ctx.project_id)
        rules: list[list[str]] = [list(r) for r in current["rules"]]
        sections = current["sections"]
        existing_blob = "\n".join(
            [*(f"{r[0]} {r[1]}" for r in rules if len(r) >= 2),
             *(f"{f[0]} {f[1]}" for s in sections for f in (s.get("fields") or []) if len(f) >= 2)]
        ).lower()
        added = 0
        for mem in memories:
            text = str(mem.get("text") or "").strip()
            if not text:
                continue
            rule = _memory_to_rule(text)
            if any(r[0].lower() == rule[0].lower() or (rule[1][:24].lower() and rule[1][:24].lower() in r[1].lower()) for r in rules):
                continue
            if rule[1][:24].lower() and rule[1][:24].lower() in existing_blob:
                continue
            rules.append(rule)
            existing_blob += "\n" + rule[0].lower() + " " + rule[1].lower()
            added += 1
        ts = rt.now()
        conn.execute(
            """INSERT INTO project_spec_rules(project_id, rules_json, sections_json, updated_by, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT (project_id) DO UPDATE SET
                rules_json=excluded.rules_json, sections_json=excluded.sections_json,
                updated_by=excluded.updated_by, updated_at=excluded.updated_at""",
            (ctx.project_id, json.dumps(rules, ensure_ascii=False), json.dumps(sections, ensure_ascii=False), ctx.user_id, ts),
        )
    return {"addedCount": added, "totalRules": len(rules), "memoryCount": len(memories)}


class MemorySearchArgs(BaseModel):
    query: str = Field(default="", description="检索关键词；留空则返回全部记忆")


@register_tool(
    name="memory_search",
    description="检索当前项目沉淀的测试规范与排错经验记忆（LangMem）。",
    domain="governance",
    risk="read",
    args_model=MemorySearchArgs,
    tags=["memory", "read"],
)
def _memory_search(args: MemorySearchArgs, ctx: ToolContext) -> dict[str, Any]:
    q = (args.query or "").strip()
    if not q:
        return {"items": load_project_memories(rt, ctx.project_id)}
    memory = active_project_memory(rt)
    scope = f"project:{ctx.project_id}"
    return {"items": memory.search(scope, q)}


class MemorySaveArgs(BaseModel):
    content: str = Field(min_length=1, max_length=500, description="待记住的规范或经验文本（禁止包含密码/Token/密钥）")


@register_tool(
    name="memory_save",
    description="向当前项目记忆库保存一条测试规范或排错经验（内置密钥检测，拒绝保存明文凭据）。",
    domain="governance",
    risk="write",
    args_model=MemorySaveArgs,
    tags=["memory", "write"],
)
def _memory_save(args: MemorySaveArgs, ctx: ToolContext) -> dict[str, Any]:
    memory = active_project_memory(rt)
    scope = f"project:{ctx.project_id}"
    ok, message, item = memory.remember_item(scope, args.content)
    if not ok:
        raise ToolError("memory_rejected", message, status_code=400)
    return {"saved": True, "message": message, "item": item}

"""Phase 3 domain tools: dependency graph, business flows, recipes, datasets, spec diffs, and test plans."""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..routers.recipes import _discover_recipe_templates, _recipe_bindings, recipe_wire
from ..runtime import rt
from ..services.dependencies import analyze_project_dependencies
from ..services.openapi import decode_endpoint
from ..services.plans import plan_wire
from ..services.spec_diff import spec_diff_wire
from .registry import ToolContext, ToolError, register_tool


class EmptyArgs(BaseModel):
    pass


# ---------------------------------------------------------------------------
# 1. Dependency Graph & Business Flows
# ---------------------------------------------------------------------------

@register_tool(
    name="dep_graph_get",
    description="获取当前项目基于 OpenAPI 自动解析的接口依赖图谱（DAG）、推荐链路及现有业务流风险诊断。",
    domain="flows",
    risk="read",
    args_model=EmptyArgs,
    tags=["dependencies", "flows", "read"],
)
def _dep_graph_get(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        spec_types = {
            r["id"]: r["source_type"]
            for r in conn.execute("SELECT id, source_type FROM specs WHERE project_id=?", (ctx.project_id,)).fetchall()
        }
        endpoints = [
            decode_endpoint(r)
            for r in conn.execute("SELECT * FROM endpoints WHERE project_id=?", (ctx.project_id,)).fetchall()
        ]
        flow_rows = conn.execute(
            """SELECT f.id, f.name, f.case_id, f.endpoint_ids_json, c.steps_json
               FROM flows f LEFT JOIN cases c ON c.id=f.case_id
               WHERE f.project_id=?""",
            (ctx.project_id,),
        ).fetchall()
    flows = [
        {
            "id": r["id"],
            "name": r["name"],
            "caseId": r["case_id"],
            "endpointIds": json.loads(r["endpoint_ids_json"] or "[]"),
            "steps": json.loads(r["steps_json"] or "[]"),
        }
        for r in flow_rows
    ]
    return analyze_project_dependencies(endpoints, flows=flows, spec_types=spec_types)


@register_tool(
    name="flow_list",
    description="列出当前项目的业务流程清单（含步骤数、关联用例 ID 与更新时间）。",
    domain="flows",
    risk="read",
    args_model=EmptyArgs,
    tags=["flows", "read"],
)
def _flow_list(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        rows = conn.execute(
            """SELECT f.id, f.name, f.case_id, f.endpoint_ids_json, f.updated_at, c.steps_json, c.enabled
               FROM flows f LEFT JOIN cases c ON c.id=f.case_id
               WHERE f.project_id=? ORDER BY f.updated_at DESC, f.id DESC""",
            (ctx.project_id,),
        ).fetchall()
    items = []
    for r in rows:
        steps = json.loads(r["steps_json"] or "[]")
        items.append({
            "id": r["id"],
            "name": r["name"],
            "caseId": r["case_id"],
            "stepCount": len(steps),
            "enabled": bool(r["enabled"]) if r["enabled"] is not None else True,
            "updatedAt": r["updated_at"],
        })
    return {"items": items}


class FlowGetArgs(BaseModel):
    flowId: str = Field(min_length=1, description="业务流程 ID")


@register_tool(
    name="flow_get",
    description="读取指定业务流程的完整步骤编排、变量提取（captures）、${flow.*} 引用与步骤断言。",
    domain="flows",
    risk="read",
    args_model=FlowGetArgs,
    tags=["flows", "read"],
)
def _flow_get(args: FlowGetArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            """SELECT f.id, f.name, f.case_id, f.endpoint_ids_json, f.updated_at, c.steps_json, c.enabled
               FROM flows f LEFT JOIN cases c ON c.id=f.case_id
               WHERE f.id=? AND f.project_id=?""",
            (args.flowId, ctx.project_id),
        ).fetchone()
    if not row:
        raise ToolError("not_found", f"业务流程不存在：{args.flowId}", status_code=404)
    return {
        "id": row["id"],
        "name": row["name"],
        "caseId": row["case_id"],
        "endpointIds": json.loads(row["endpoint_ids_json"] or "[]"),
        "steps": json.loads(row["steps_json"] or "[]"),
        "enabled": bool(row["enabled"]) if row["enabled"] is not None else True,
        "updatedAt": row["updated_at"],
    }


# ---------------------------------------------------------------------------
# 2. Fixture Recipes & Datasets
# ---------------------------------------------------------------------------

@register_tool(
    name="recipe_discover_templates",
    description="自动扫描当前项目 OpenAPI 中的 CRUD 成对接口，推荐配套的 Setup（造数）+ Teardown（清理）测试夹具模板。",
    domain="fixtures",
    risk="read",
    args_model=EmptyArgs,
    tags=["fixtures", "recipes", "read"],
)
def _recipe_discover_templates(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        spec_types = {
            r["id"]: r["source_type"]
            for r in conn.execute("SELECT id, source_type FROM specs WHERE project_id=?", (ctx.project_id,)).fetchall()
        }
        endpoints = [
            decode_endpoint(r)
            for r in conn.execute("SELECT * FROM endpoints WHERE project_id=?", (ctx.project_id,)).fetchall()
        ]
    return {"items": _discover_recipe_templates(endpoints, spec_types)}


class RecipeListArgs(BaseModel):
    kind: Literal["setup", "teardown"] | None = Field(default=None, description="可选筛选：setup 或 teardown")


@register_tool(
    name="recipe_list",
    description="列出当前项目已配置的 Setup / Teardown 数据配方及其被套件/执行计划的绑定引用（usedBy）。",
    domain="fixtures",
    risk="read",
    args_model=RecipeListArgs,
    tags=["fixtures", "recipes", "read"],
)
def _recipe_list(args: RecipeListArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        bindings = _recipe_bindings(conn, ctx.project_id)
        if args.kind:
            rows = conn.execute(
                "SELECT * FROM data_recipes WHERE project_id=? AND kind=? ORDER BY updated_at DESC, id DESC",
                (ctx.project_id, args.kind),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM data_recipes WHERE project_id=? ORDER BY updated_at DESC, id DESC",
                (ctx.project_id,),
            ).fetchall()
    return {"items": [recipe_wire(r, bindings) for r in rows]}


@register_tool(
    name="dataset_list",
    description="列出当前项目的参数化 JSON 数据集清单与行数。",
    domain="fixtures",
    risk="read",
    args_model=EmptyArgs,
    tags=["datasets", "fixtures", "read"],
)
def _dataset_list(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT id, name, source, rows_json, updated_at FROM datasets WHERE project_id=? ORDER BY updated_at DESC, id DESC",
            (ctx.project_id,),
        ).fetchall()
    return {
        "items": [
            {
                "id": r["id"],
                "name": r["name"],
                "source": r["source"],
                "rowCount": len(json.loads(r["rows_json"] or "[]")),
                "updatedAt": r["updated_at"],
            }
            for r in rows
        ]
    }


# ---------------------------------------------------------------------------
# 3. Spec Diffs & Release Regression Plans
# ---------------------------------------------------------------------------

class DiffListArgs(BaseModel):
    limit: int = Field(default=15, ge=1, le=50, description="返回记录数上限")


@register_tool(
    name="spec_diff_list",
    description="查看当前项目最近的 OpenAPI 文档变更 Diff 汇总（新增/变更/移除/破坏性变更与受影响用例数）。",
    domain="release",
    risk="read",
    args_model=DiffListArgs,
    tags=["spec_diff", "ci", "read"],
)
def _spec_diff_list(args: DiffListArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT * FROM spec_diffs WHERE project_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (ctx.project_id, args.limit),
        ).fetchall()
    return {"items": [spec_diff_wire(r) for r in rows]}


class DiffGetArgs(BaseModel):
    diffId: str = Field(min_length=1, description="变更 Diff ID")


@register_tool(
    name="spec_diff_get",
    description="读取指定 OpenAPI 变更 Diff 的完整明细（含破坏性变更条目及受影响用例 ID 清单）。",
    domain="release",
    risk="read",
    args_model=DiffGetArgs,
    tags=["spec_diff", "ci", "read"],
)
def _spec_diff_get(args: DiffGetArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            "SELECT * FROM spec_diffs WHERE id=? AND project_id=?",
            (args.diffId, ctx.project_id),
        ).fetchone()
    if not row:
        raise ToolError("not_found", f"变更记录不存在：{args.diffId}", status_code=404)
    return spec_diff_wire(row, include_detail=True)


@register_tool(
    name="plan_list",
    description="列出当前项目的定时/CI 执行计划、目标范围、通过率质量门禁与绑定夹具。",
    domain="release",
    risk="read",
    args_model=EmptyArgs,
    tags=["plans", "ci", "read"],
)
def _plan_list(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        env_names = {
            r["id"]: r["name"]
            for r in conn.execute("SELECT id, name FROM environments WHERE project_id=?", (ctx.project_id,)).fetchall()
        }
        rows = conn.execute(
            "SELECT * FROM test_plans WHERE project_id=? ORDER BY updated_at DESC, id DESC",
            (ctx.project_id,),
        ).fetchall()
    return {"items": [plan_wire(r, environment_name=env_names.get(r["environment_id"])) for r in rows]}

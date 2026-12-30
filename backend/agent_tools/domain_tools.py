"""Phase 3 domain tools: dependency graph, business flows, recipes, datasets, spec diffs, and test plans."""
from __future__ import annotations

import json
import uuid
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


# ---------------------------------------------------------------------------
# 4. Project Knowledge Docs (PRD / Business Rules / Architecture)
# ---------------------------------------------------------------------------

class ProjectDocListArgs(BaseModel):
    docType: Literal["prd", "business_rule", "architecture", "api_note", "other"] | None = Field(default=None, description="可选按类型筛选")
    query: str = Field(default="", description="按标题或摘要关键词检索")


@register_tool(
    name="project_doc_list",
    description="列出当前项目已导入的 PRD 需求文档、业务规则与架构说明（含摘要，不含全文）。",
    domain="knowledge",
    risk="read",
    args_model=ProjectDocListArgs,
    tags=["prd", "docs", "read"],
)
def _project_doc_list(args: ProjectDocListArgs, ctx: ToolContext) -> dict[str, Any]:
    q = (args.query or "").strip().lower()
    with rt.db() as conn:
        rows = conn.execute(
            "SELECT id, title, doc_type, source_name, summary, char_count, updated_at FROM project_docs WHERE project_id=? ORDER BY updated_at DESC, id DESC",
            (ctx.project_id,),
        ).fetchall()
    items = []
    for r in rows:
        if args.docType and r["doc_type"] != args.docType:
            continue
        if q and q not in f"{r['title']} {r['summary']} {r['source_name']}".lower():
            continue
        items.append({
            "id": r["id"],
            "title": r["title"],
            "docType": r["doc_type"],
            "sourceName": r["source_name"],
            "summary": r["summary"],
            "charCount": r["char_count"],
            "updatedAt": r["updated_at"],
        })
    return {"items": items}


class ProjectDocGetArgs(BaseModel):
    docId: str = Field(min_length=1, description="项目文档 ID")


@register_tool(
    name="project_doc_get",
    description="读取指定 PRD 或项目知识文档的完整正文，用于理解业务规则、状态机和角色权限矩阵。",
    domain="knowledge",
    risk="read",
    args_model=ProjectDocGetArgs,
    tags=["prd", "docs", "read"],
)
def _project_doc_get(args: ProjectDocGetArgs, ctx: ToolContext) -> dict[str, Any]:
    with rt.db() as conn:
        row = conn.execute(
            "SELECT * FROM project_docs WHERE id=? AND project_id=?",
            (args.docId, ctx.project_id),
        ).fetchone()
    if not row:
        raise ToolError("not_found", f"项目文档不存在：{args.docId}", status_code=404)
    return {
        "id": row["id"],
        "title": row["title"],
        "docType": row["doc_type"],
        "sourceName": row["source_name"],
        "summary": row["summary"],
        "charCount": row["char_count"],
        "content": row["content_text"],
        "updatedAt": row["updated_at"],
    }


class ProjectDocSaveArgs(BaseModel):
    title: str = Field(min_length=1, max_length=160, description="文档标题")
    docType: Literal["prd", "business_rule", "architecture", "api_note", "other"] = Field(default="prd", description="文档类型")
    content: str = Field(min_length=1, description="UTF-8 文档正文（拒绝包含明文密码/Token/密钥）")
    sourceName: str = Field(default="agent-import", description="来源文件名或备注")


@register_tool(
    name="project_doc_save",
    description="导入或更新一份项目知识文档（PRD / 业务规则 / 架构说明），自动去重并拦截明文凭据。",
    domain="knowledge",
    risk="write",
    args_model=ProjectDocSaveArgs,
    tags=["prd", "docs", "write"],
)
def _project_doc_save(args: ProjectDocSaveArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.docs import upsert_project_doc

    try:
        with rt.db() as conn:
            doc, deduplicated = upsert_project_doc(
                conn,
                project_id=ctx.project_id,
                title=args.title,
                content_text=args.content,
                doc_type=args.docType,
                source_name=args.sourceName,
                created_by=ctx.user_id,
            )
    except ValueError as exc:
        raise ToolError("invalid_document", str(exc), status_code=400) from None
    return {**doc, "deduplicated": deduplicated}


# ---------------------------------------------------------------------------
# 5. Case Quality Audit & Coverage Gap Scanning
# ---------------------------------------------------------------------------

class CaseReviewArgs(BaseModel):
    endpointId: str | None = Field(default=None, description="可选按接口 ID 筛选体检范围")
    onlyIssues: bool = Field(default=False, description="为 true 时仅返回待修改或无效的用例")


@register_tool(
    name="case_review",
    description="对测试用例执行五维质量体检（业务断言完整性、负向路径参数真实性、authOverride 误用、$.data.* 包裹路径、重复签名），输出可用/待修改/无效评分。",
    domain="governance",
    risk="read",
    args_model=CaseReviewArgs,
    tags=["quality", "review", "read"],
)
def _case_review(args: CaseReviewArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.cases import case_wire
    from ..services.quality import audit_cases_quality

    with rt.db() as conn:
        case_rows = conn.execute("SELECT * FROM cases WHERE project_id=?", (ctx.project_id,)).fetchall()
        ep_rows = conn.execute("SELECT * FROM endpoints WHERE project_id=?", (ctx.project_id,)).fetchall()
    cases = [case_wire(r) for r in case_rows]
    if args.endpointId:
        cases = [c for c in cases if c.get("endpointId") == args.endpointId]
    ep_map = {r["id"]: decode_endpoint(r) for r in ep_rows}
    report = audit_cases_quality(cases, ep_map)
    if args.onlyIssues:
        report["items"] = [i for i in report["items"] if i["verdict"] != "ready"]
    return report


@register_tool(
    name="coverage_gap_scan",
    description="对比 OpenAPI 文档契约与已有测试用例，扫描未覆盖接口、缺少负向用例的接口以及未覆盖的文档错误码。",
    domain="governance",
    risk="read",
    args_model=EmptyArgs,
    tags=["coverage", "quality", "read"],
)
def _coverage_gap_scan(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.cases import case_wire
    from ..services.quality import scan_coverage_gaps

    with rt.db() as conn:
        spec_types = {
            r["id"]: r["source_type"]
            for r in conn.execute("SELECT id, source_type FROM specs WHERE project_id=?", (ctx.project_id,)).fetchall()
        }
        ep_rows = conn.execute("SELECT * FROM endpoints WHERE project_id=?", (ctx.project_id,)).fetchall()
        case_rows = conn.execute("SELECT * FROM cases WHERE project_id=?", (ctx.project_id,)).fetchall()
    endpoints = [decode_endpoint(r) for r in ep_rows]
    cases = [case_wire(r) for r in case_rows]
    return scan_coverage_gaps(endpoints, cases, spec_types=spec_types)


# ---------------------------------------------------------------------------
# 6. LLM Usage Ledger & Evolution Candidate Gate
# ---------------------------------------------------------------------------

@register_tool(
    name="llm_usage_summary",
    description="查看当前项目的 LLM 调用账本汇总（总调用数、成功率、估算 Token、平均耗时、按阶段/模型分布）。",
    domain="governance",
    risk="read",
    args_model=EmptyArgs,
    tags=["llm", "cost", "analytics", "read"],
)
def _llm_usage_summary(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..services.usage import summarize_llm_usage

    with rt.db() as conn:
        return summarize_llm_usage(conn, ctx.project_id)


class CandidateScoreArgs(BaseModel):
    candidate: dict[str, Any] = Field(description="待评估的候选用例对象（含 name/expectedStatus/assertions/pathValues 等）")
    endpointId: str | None = Field(default=None, description="可选关联接口 ID，用于校验前置条件与 $.data.* 包裹路径")
    threshold: float = Field(default=0.90, ge=0.0, le=1.0, description="准入门槛分（默认 0.90）")


@register_tool(
    name="candidate_score",
    description="对 AI 生成的补测候选用例进行确定性评分门控（低于阈值自动 reject，防止低质量仅状态码用例入库）。",
    domain="governance",
    risk="read",
    args_model=CandidateScoreArgs,
    tags=["evolution", "quality", "read"],
)
def _candidate_score(args: CandidateScoreArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..services.quality import score_candidate_case

    ep = None
    if args.endpointId:
        with rt.db() as conn:
            row = conn.execute(
                "SELECT * FROM endpoints WHERE id=? AND project_id=?", (args.endpointId, ctx.project_id)
            ).fetchone()
            if row:
                ep = decode_endpoint(row)
    return score_candidate_case(args.candidate, endpoint=ep, threshold=args.threshold)


class ProjectDocSearchArgs(BaseModel):
    query: str = Field(min_length=1, description="检索关键词或自然语言问题（如“优惠券删除权限”、“订单取消状态机”）")
    docType: str | None = Field(default=None, description="可选文档类型过滤：prd | business_rule | architecture | api_note | other")
    limit: int = Field(default=6, ge=1, le=20, description="返回最相关分块数量")


@register_tool(
    name="project_doc_search",
    description="对项目知识库（PRD/业务规则/架构文档）进行分块检索，精准召回相关段落而非整篇塞入上下文。",
    domain="governance",
    risk="read",
    args_model=ProjectDocSearchArgs,
    tags=["doc", "knowledge", "rag", "read"],
)
def _project_doc_search(args: ProjectDocSearchArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..services.knowledge import search_doc_chunks

    with rt.db() as conn:
        items = search_doc_chunks(conn, ctx.project_id, args.query, limit=args.limit, doc_type=args.docType)
    return {"query": args.query, "count": len(items), "items": items}


class DefectListArgs(BaseModel):
    status: str | None = Field(default=None, description="可选状态过滤：open | confirmed | in_progress | resolved | closed | wontfix")
    runId: str | None = Field(default=None, description="可选来源执行报告 ID")


@register_tool(
    name="defect_list",
    description="查询当前项目的接口缺陷列表及按状态汇总统计。",
    domain="governance",
    risk="read",
    args_model=DefectListArgs,
    tags=["defect", "bug", "read"],
)
def _defect_list(args: DefectListArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.defects import _defect_wire

    sql = "SELECT * FROM defects WHERE project_id=?"
    params: list[Any] = [ctx.project_id]
    if args.status:
        sql += " AND status=?"
        params.append(args.status)
    if args.runId:
        sql += " AND run_id=?"
        params.append(args.runId)
    sql += " ORDER BY created_at DESC, id DESC LIMIT 100"
    with rt.db() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    items = [_defect_wire(r) for r in rows]
    by_status: dict[str, int] = {}
    for item in items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    return {"items": items, "summary": {"total": len(items), "byStatus": by_status}}


class DefectCreateArgs(BaseModel):
    title: str = Field(min_length=1, max_length=200, description="缺陷标题")
    severity: str = Field(default="major", description="严重程度：blocker | critical | major | minor")
    runId: str | None = Field(default=None, description="关联执行报告 ID")
    caseId: str | None = Field(default=None, description="关联测试用例 ID")
    caseName: str = Field(default="", description="关联用例名称")
    summary: str = Field(default="", description="缺陷描述与复现说明")


@register_tool(
    name="defect_create",
    description="创建一条接口缺陷记录（需人工确认）。自动脱敏附带上下文。",
    domain="governance",
    risk="write",
    requires_confirmation=True,
    args_model=DefectCreateArgs,
    tags=["defect", "bug", "write"],
)
def _defect_create(args: DefectCreateArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.defects import create_defect_record

    with rt.db() as conn:
        return create_defect_record(
            conn,
            project_id=ctx.project_id,
            title=args.title,
            severity=args.severity if args.severity in {"blocker", "critical", "major", "minor"} else "major",
            run_id=args.runId,
            case_id=args.caseId,
            case_name=args.caseName,
            summary=args.summary,
            created_by=ctx.user_id,
        )


@register_tool(
    name="ui_runtime_status",
    description="探测本机 Playwright UI 自动化引擎是否已安装及安装命令。",
    domain="ui",
    risk="read",
    args_model=EmptyArgs,
    tags=["ui", "playwright", "read"],
)
def _ui_runtime_status(_args: EmptyArgs, _ctx: ToolContext) -> dict[str, Any]:
    from ..services.ui_runner import check_playwright_runtime

    return check_playwright_runtime()


@register_tool(
    name="ui_page_list",
    description="列出当前项目的 UI 页面对象（Page Objects）及元素定位器数量。",
    domain="ui",
    risk="read",
    args_model=EmptyArgs,
    tags=["ui", "page_object", "read"],
)
def _ui_page_list(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.ui_automation import _page_wire

    with rt.db() as conn:
        pages = conn.execute("SELECT * FROM ui_pages WHERE project_id=? ORDER BY updated_at DESC", (ctx.project_id,)).fetchall()
        counts = conn.execute(
            "SELECT page_id, COUNT(*) AS cnt FROM ui_elements WHERE project_id=? GROUP BY page_id",
            (ctx.project_id,),
        ).fetchall()
        cnt_map = {r["page_id"]: int(r["cnt"]) for r in counts}
    items = [{**_page_wire(r), "elementCount": cnt_map.get(r["id"], 0)} for r in pages]
    return {"items": items}


@register_tool(
    name="ui_case_list",
    description="列出当前项目的 Playwright UI 自动化测试用例及最近执行状态。",
    domain="ui",
    risk="read",
    args_model=EmptyArgs,
    tags=["ui", "case", "read"],
)
def _ui_case_list(_args: EmptyArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.ui_automation import _case_wire

    with rt.db() as conn:
        rows = conn.execute("SELECT * FROM ui_cases WHERE project_id=? ORDER BY updated_at DESC", (ctx.project_id,)).fetchall()
    return {"items": [_case_wire(r) for r in rows]}


class UiCaseGenerateArgs(BaseModel):
    goal: str = Field(min_length=1, max_length=1000, description="自然语言 UI 测试目标（如“打开登录页输入账号密码并验证跳转”）")
    startUrl: str = Field(default="/", description="起始路径或完整 URL")
    pageId: str | None = Field(default=None, description="可选关联页面对象 ID，用于自动引用元素定位器")
    save: bool = Field(default=False, description="是否直接写入用例库（默认仅生成预览草稿）")


@register_tool(
    name="ui_case_generate",
    description="根据自然语言目标生成结构化 Playwright UI 步骤用例（含备选定位器与截图断言）。",
    domain="ui",
    risk="write",
    requires_confirmation=True,
    args_model=UiCaseGenerateArgs,
    tags=["ui", "playwright", "generate", "write"],
)
def _ui_case_generate(args: UiCaseGenerateArgs, ctx: ToolContext) -> dict[str, Any]:
    from ..routers.ui_automation import _case_wire, _elem_wire
    from ..services.ui_runner import generate_ui_steps_from_goal

    elems: list[dict[str, Any]] = []
    if args.pageId:
        with rt.db() as conn:
            erows = conn.execute("SELECT * FROM ui_elements WHERE project_id=? AND page_id=?", (ctx.project_id, args.pageId)).fetchall()
            elems = [_elem_wire(r) for r in erows]
    steps = generate_ui_steps_from_goal(args.goal, start_url=args.startUrl, elements=elems)
    title = f"AI 生成：{args.goal[:36]}"
    if not args.save:
        return {"name": title, "startUrl": args.startUrl, "steps": steps, "saved": False}
    cid = uuid.uuid4().hex[:12]
    ts = rt.now()
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO ui_cases (id, project_id, name, description, start_url, steps_json, tags_json, enabled, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (cid, ctx.project_id, title, args.goal, args.startUrl or "/", json.dumps(steps, ensure_ascii=False), json.dumps(["AI生成"], ensure_ascii=False), ctx.user_id, ts, ts),
        )
        row = conn.execute("SELECT * FROM ui_cases WHERE id=?", (cid,)).fetchone()
    return {**_case_wire(row), "saved": True}




"""Datasets, multi-step business flows, and test suites routes."""
from __future__ import annotations

import json
import queue
import re
import threading
import uuid
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from ..runtime import rt
from ..ai_connection import AiConnection
from ..environment_login import is_login_route
from ..project_memory import load_project_memories
from ..pytest_harness.assertions import validate_assertions_payload
from ..pytest_harness.variables import VARIABLE_NAME, request_variable_names
from ..security import AuthContext, require_project
from ..services.dependencies import (
    _pointer_exists_in_schema, analyze_project_dependencies, auto_wire_steps, build_flow_draft,
    extract_response_fields,
)
from ..services.openapi import decode_endpoint, positive_status, resolved_params, response_business_codes, sample_value
from ..shop_flow import ROUTES as SHOP_ROUTES, ShopAction, output_names
from .providers import resolve_ai_connection

router = APIRouter()


class DatasetRequest(BaseModel):
    name: str
    rows: Any


@router.get("/api/datasets")
def list_datasets(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute("SELECT * FROM datasets WHERE project_id=? ORDER BY updated_at DESC", (auth.project_id,)).fetchall()
    return {"items": [{"id": row["id"], "name": row["name"], "source": row["source"], "rowCount": len(json.loads(row["rows_json"])), "updatedAt": row["updated_at"]} for row in rows]}


@router.post("/api/datasets")
def create_dataset(body: DatasetRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    rows = body.rows if isinstance(body.rows, list) else [body.rows]
    dataset_id = uuid.uuid4().hex[:12]
    with rt.db() as connection:
        connection.execute("INSERT INTO datasets(id,project_id,name,source,rows_json,updated_at) VALUES(?,?,?,?,?,?)",
                           (dataset_id, auth.project_id, body.name.strip(), "本地 JSON", json.dumps(rows, ensure_ascii=False), rt.now()))
    return {"id": dataset_id, "rowCount": len(rows)}


@router.get("/api/datasets/{dataset_id}")
def get_dataset(dataset_id: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute("SELECT * FROM datasets WHERE id=? AND project_id=?", (dataset_id, auth.project_id)).fetchone()
    if not row:
        raise HTTPException(404, "数据集不存在")
    rows = json.loads(row["rows_json"] or "[]")
    return {"id": row["id"], "name": row["name"], "source": row["source"], "rows": rows, "rowCount": len(rows), "updatedAt": row["updated_at"]}


@router.put("/api/datasets/{dataset_id}")
def update_dataset(dataset_id: str, body: DatasetRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "数据集名称不能为空")
    rows = body.rows if isinstance(body.rows, list) else [body.rows]
    with rt.db() as connection:
        res = connection.execute(
            "UPDATE datasets SET name=?, rows_json=?, updated_at=? WHERE id=? AND project_id=?",
            (name, json.dumps(rows, ensure_ascii=False), rt.now(), dataset_id, auth.project_id),
        )
        if res.rowcount == 0:
            raise HTTPException(404, "数据集不存在")
    return {"id": dataset_id, "name": name, "rowCount": len(rows)}


@router.delete("/api/datasets/{dataset_id}")
def delete_dataset(dataset_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        res = connection.execute("DELETE FROM datasets WHERE id=? AND project_id=?", (dataset_id, auth.project_id))
        if res.rowcount == 0:
            raise HTTPException(404, "数据集不存在")
    return {"deleted": True, "id": dataset_id}


class FlowRequest(BaseModel):
    name: str
    description: str | None = None
    endpointIds: list[str] = Field(min_length=2, max_length=100)
    steps: list[dict[str, Any]] | None = None
    environmentId: str | None = None
    priority: Literal["important", "high", "medium", "low"] | None = None
    enabled: bool | None = None


class ResponseCapture(BaseModel):
    name: str
    pointer: str
    secret: bool = True


class FlowStep(BaseModel):
    endpointId: str | None = None
    name: str = ""
    description: str = ""
    method: str
    path: str
    pathValues: dict[str, Any] = Field(default_factory=dict)
    query: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    body: Any = None
    expectedStatus: int = Field(ge=100, le=599)
    authOverride: Literal["none"] | None = None
    captures: list[ResponseCapture] = Field(default_factory=list)
    shopAction: ShopAction | None = None
    expectedBusinessCodes: list[int | str] | None = None
    assertions: list[dict[str, Any]] | None = None


def step_from_endpoint(endpoint):
    path_values, query, headers = resolved_params(endpoint)
    schema = (endpoint.get("body") or {}).get("schema", {})
    return {"name": endpoint["summary"] or endpoint["path"], "method": endpoint["method"], "path": endpoint["path"],
            "pathValues": path_values, "query": query, "headers": headers,
            "body": sample_value(schema) if schema else None, "expectedStatus": positive_status(endpoint), "captures": []}


@router.get("/api/flows/step-template")
def get_flow_step(endpointId: str, auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute("SELECT * FROM endpoints WHERE id=? AND project_id=?", (endpointId, auth.project_id)).fetchone()
    if not row:
        raise HTTPException(404, "接口不存在")
    ep = decode_endpoint(row)
    template = step_from_endpoint(ep)
    template["responseFields"] = extract_response_fields(ep)[:25]
    return template


@router.get("/api/dependencies/graph")
def get_dependency_graph(auth: AuthContext = require_project("viewer", token_scope="read")):
    pid = auth.project_id
    with rt.db() as connection:
        spec_types = {
            row["id"]: row["source_type"]
            for row in connection.execute("SELECT id, source_type FROM specs WHERE project_id=?", (pid,)).fetchall()
        }
        endpoints = [
            decode_endpoint(row)
            for row in connection.execute(
                "SELECT * FROM endpoints WHERE project_id=? ORDER BY spec_id DESC, method, path", (pid,)
            ).fetchall()
        ]
        flow_rows = connection.execute(
            """SELECT flows.*,cases.steps_json,cases.environment_id,cases.enabled,cases.priority
            FROM flows JOIN cases ON cases.id=flows.case_id
            WHERE flows.project_id=?
            ORDER BY flows.updated_at DESC, flows.id""",
            (pid,),
        ).fetchall()
        flows = [flow_wire(row) for row in flow_rows]
    return analyze_project_dependencies(endpoints, flows, spec_types)


class BuildFlowDraftRequest(BaseModel):
    targetEndpointId: str | None = None
    endpointIds: list[str] = Field(default_factory=list)
    includePrerequisites: bool = True
    name: str | None = None


@router.post("/api/dependencies/build-flow")
def build_flow_from_graph(body: BuildFlowDraftRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    with rt.db() as connection:
        spec_types = {
            row["id"]: row["source_type"]
            for row in connection.execute("SELECT id, source_type FROM specs WHERE project_id=?", (pid,)).fetchall()
        }
        endpoints = [
            decode_endpoint(row)
            for row in connection.execute("SELECT * FROM endpoints WHERE project_id=?", (pid,)).fetchall()
        ]
    try:
        return build_flow_draft(
            endpoints,
            target_endpoint_id=body.targetEndpointId,
            endpoint_ids=body.endpointIds,
            include_prerequisites=body.includePrerequisites,
            name=body.name,
            spec_types=spec_types,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


class AutoWireRequest(BaseModel):
    steps: list[dict[str, Any]] = Field(min_length=1, max_length=100)


@router.post("/api/flows/auto-wire")
def auto_wire_flow_steps(body: AutoWireRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    with rt.db() as connection:
        endpoints = [
            decode_endpoint(row)
            for row in connection.execute("SELECT * FROM endpoints WHERE project_id=?", (pid,)).fetchall()
        ]
    ep_by_id = {ep["id"]: ep for ep in endpoints}
    wired_steps, wires = auto_wire_steps(body.steps, ep_by_id)
    return {"steps": wired_steps, "wiredCount": len(wires), "wires": wires}


class AiFlowGenerateRequest(BaseModel):
    goal: str = Field(min_length=2, max_length=2000)
    llm: AiConnection | None = None
    useServerAi: bool = False
    autoIncludeLogin: bool = True
    applySpecAssertions: bool = True


def _collect_all_flow_wires(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect every effective upstream->downstream variable wire across steps (both LLM-created and auto-wired)."""
    captured_at: dict[str, tuple[int, str]] = {}
    wires: list[dict[str, Any]] = []
    seen: set[tuple[int, int, str]] = set()
    for idx, step in enumerate(steps):
        for ref in sorted(request_variable_names(step)):
            if not ref.startswith("flow."):
                continue
            var_name = ref[5:]
            if var_name in captured_at:
                src_idx, src_ptr = captured_at[var_name]
                key = (src_idx + 1, idx + 1, var_name)
                if key not in seen:
                    seen.add(key)
                    wires.append({
                        "fromStep": src_idx + 1,
                        "toStep": idx + 1,
                        "variable": var_name,
                        "pointer": src_ptr,
                        "targetLocation": "request",
                        "targetField": var_name,
                    })
        for cap in step.get("captures") or []:
            cname = str(cap.get("name") or "").strip()
            cptr = str(cap.get("pointer") or "").strip()
            if cname:
                captured_at[cname] = (idx, cptr)
    return wires


def _polish_flow_steps(
    steps: list[dict[str, Any]],
    ep_by_id: dict[str, dict[str, Any]],
    spec_rules: dict[str, Any],
    *,
    apply_spec_assertions: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Auto-fix capture pointers against 2xx response schemas and attach required spec-rule assertions."""
    notes: list[str] = []
    rules_list = spec_rules.get("rules") or []
    required_blob = "\n".join(
        f"{r[0]} {r[1]}" for r in rules_list if isinstance(r, list) and len(r) >= 3 and r[2] == "必选"
    )
    wants_code_assertion = apply_spec_assertions and ("业务码" in required_blob or "$.code" in required_blob)

    for idx, step in enumerate(steps):
        ep = ep_by_id.get(step.get("endpointId") or "") or next(
            (e for e in ep_by_id.values() if e["method"] == step.get("method") and e["path"] == step.get("path")),
            None,
        )
        if not ep:
            continue
        # 1. Auto-fix wrong capture JSON Pointers (e.g. /id -> /data/id)
        for cap in step.get("captures") or []:
            cptr = str(cap.get("pointer") or "").strip()
            if not cptr:
                continue
            ok, suggested = _pointer_exists_in_schema(ep, cptr)
            if not ok and suggested:
                cap["pointer"] = suggested
                notes.append(f"步骤 {idx + 1} 提取路径已按响应 Schema 自动修正：{cptr} → {suggested}")

        # 2. Attach required $.code assertion per project spec rules
        assertions = list(step.get("assertions") or [])
        if wants_code_assertion and not any(
            isinstance(a, dict) and a.get("type") == "jsonpath" and (a.get("target") or a.get("path")) in {"$.code", "$.errCode", "$.errorCode"}
            for a in assertions
        ):
            codes = response_business_codes(ep.get("responses") or {}, int(step.get("expectedStatus") or 200), positive=True)
            if len(codes) == 1:
                assertions.insert(0, {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": codes[0]})
        step["assertions"] = assertions

    return steps, notes


def _execute_ai_flow_generation(
    body: AiFlowGenerateRequest,
    pid: str,
    on_progress: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    from .agent import generate_agent_flow_with_llm
    from .cases import load_create_testcase_prompt, select_generation_endpoints
    from .workspace_state import format_spec_rules_for_prompt, load_project_spec_rules

    def emit(percent: int, stage: str, message: str) -> None:
        if on_progress:
            on_progress(percent, stage, message)

    emit(8, "validate", "正在校验 AI 模型配置与项目规范…")
    with rt.db() as connection:
        llm_config = resolve_ai_connection(connection, pid, body.llm)
        spec_rules = load_project_spec_rules(connection, pid)
        spec_types = {
            row["id"]: row["source_type"]
            for row in connection.execute("SELECT id, source_type FROM specs WHERE project_id=?", (pid,)).fetchall()
        }
        all_eps = [
            decode_endpoint(r)
            for r in connection.execute(
                "SELECT * FROM endpoints WHERE project_id=? ORDER BY spec_id DESC, method, path", (pid,)
            ).fetchall()
        ]
    if not all_eps:
        raise HTTPException(404, "项目还没有接口，请先导入接口文档")
    if llm_config is None:
        raise HTTPException(400, "尚未配置 AI 模型，请在「接入 AI」配置或使用「从依赖图谱一键生成」")

    all_by_id = {ep["id"]: ep for ep in all_eps}
    prompt = load_create_testcase_prompt()
    memories = [m["text"] for m in load_project_memories(rt, pid)]
    prompt_rules = format_spec_rules_for_prompt(spec_rules)
    emit(
        18,
        "load_context",
        f"已加载 {len(spec_rules['rules'])} 条测试规范"
        + (f"与 {len(memories)} 条项目记忆" if memories else "")
        + "，准备匹配目标接口…",
    )

    user_context: dict[str, Any] = {
        "extraConditions": body.goal.strip(),
        "attachment": None,
        **({"projectMemories": memories[:15]} if memories else {}),
        **({"projectSpecRules": prompt_rules[:25]} if prompt_rules else {}),
    }
    planning: dict[str, Any] = {}
    try:
        endpoint_ids = select_generation_endpoints(
            llm_config, prompt, user_context, planning=planning, project_id=pid, on_progress=on_progress,
        )
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from None

    ordered_eps = [all_by_id[eid] for eid in endpoint_ids if eid in all_by_id]
    if not ordered_eps:
        raise HTTPException(422, "未匹配到符合需求的接口，请补充具体模块、动作或路径描述")

    # Auto-prepend login endpoint when any matched endpoint requires auth and autoIncludeLogin is enabled
    notes: list[str] = []
    if body.autoIncludeLogin and any(ep.get("security") for ep in ordered_eps) and not any(
        not ep.get("security") and is_login_route(ep["method"], ep["path"]) for ep in ordered_eps
    ):
        # Prefer real imported login endpoint over sample spec
        login_candidates = [
            ep for ep in all_eps
            if not ep.get("security") and is_login_route(ep["method"], ep["path"])
        ]
        login_ep = next((ep for ep in login_candidates if spec_types.get(ep.get("specId")) != "sample"), None) or (
            login_candidates[0] if login_candidates else None
        )
        if login_ep:
            ordered_eps.insert(0, login_ep)
            notes.append(f"检测到后续步骤需要鉴权，已自动补齐前置登录步骤：{login_ep['method']} {login_ep['path']}")

    preview_route = " → ".join(f"{ep['method']} {ep['path']}" for ep in ordered_eps[:4])
    if len(ordered_eps) > 4:
        preview_route += f" 等 {len(ordered_eps)} 步"
    emit(54, "endpoints_ready", f"已锁定业务链路（{len(ordered_eps)} 步）：{preview_route}")

    if len(ordered_eps) < 2:
        emit(72, "expand_graph", "仅匹配到 1 个目标接口，正在通过依赖图谱自动反推完整前置步骤…")
        draft = build_flow_draft(
            all_eps, target_endpoint_id=ordered_eps[0]["id"],
            include_prerequisites=True, name=body.goal.strip()[:60], spec_types=spec_types,
        )
        polished, fix_notes = _polish_flow_steps(
            draft["steps"], all_by_id, spec_rules, apply_spec_assertions=body.applySpecAssertions,
        )
        all_wires = _collect_all_flow_wires(polished)
        return {
            **draft,
            "steps": polished,
            "wires": all_wires,
            "notes": [*notes, *fix_notes, "已通过依赖图谱自动补齐前置依赖步骤"],
            "assertionCount": sum(len(s.get("assertions") or []) for s in polished),
        }

    emit(66, "generate_flow", f"正在调用 AI 编排 {len(ordered_eps)} 个步骤的请求参数与响应提取…")
    used_fallback = False
    try:
        flow_case = generate_agent_flow_with_llm(ordered_eps, llm_config, prompt=prompt, user_context=user_context)
        raw_steps = flow_case.get("steps") or []
    except (ValueError, HTTPException):
        used_fallback = True
        raw_steps = [step_from_endpoint(ep) | {"endpointId": ep["id"]} for ep in ordered_eps]
        flow_case = {"name": body.goal.strip()[:60], "steps": raw_steps}
        notes.append("模型输出变量格式不完整，已自动切换本地依赖串联引擎补齐参数与提取规则")

    emit(84, "auto_wire", "正在执行变量自动串联、响应路径纠偏与测试规范断言校验…")
    wired_steps, _ = auto_wire_steps(raw_steps, all_by_id)
    polished_steps, fix_notes = _polish_flow_steps(
        wired_steps, all_by_id, spec_rules, apply_spec_assertions=body.applySpecAssertions,
    )
    all_wires = _collect_all_flow_wires(polished_steps)
    assertion_count = sum(len(s.get("assertions") or []) for s in polished_steps)
    all_notes = [*notes, *fix_notes]

    flow_name = str(flow_case.get("name") or body.goal.strip()).strip()[:120]
    mode_tag = "依赖引擎兜底" if used_fallback else "AI 编排"
    return {
        "name": flow_name,
        "description": f"{mode_tag}（{len(polished_steps)} 步，串联 {len(all_wires)} 处变量，含 {assertion_count} 条步骤断言）",
        "endpointIds": [step.get("endpointId") or ordered_eps[i]["id"] for i, step in enumerate(polished_steps)],
        "steps": polished_steps,
        "wires": all_wires,
        "notes": all_notes,
        "assertionCount": assertion_count,
    }


@router.post("/api/flows/ai-generate")
def ai_generate_flow_draft(body: AiFlowGenerateRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return _execute_ai_flow_generation(body, auth.project_id)


@router.post("/api/flows/ai-generate/stream")
def ai_generate_flow_draft_stream(body: AiFlowGenerateRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def on_progress(percent: int, stage: str, message: str) -> None:
        events.put({"type": "progress", "percent": percent, "stage": stage, "message": message})

    def worker() -> None:
        try:
            draft = _execute_ai_flow_generation(body, pid, on_progress=on_progress)
            events.put({
                "type": "done",
                "percent": 100,
                "result": draft,
                "message": f"编排完成：「{draft['name']}」（{len(draft['steps'])} 步，{len(draft['wires'])} 处变量串联）",
            })
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            events.put({"type": "error", "status": exc.status_code, "detail": detail})
        except Exception as exc:
            events.put({"type": "error", "status": 500, "detail": f"流程生成失败：{exc}"})
        finally:
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        while True:
            try:
                item = events.get(timeout=5.0)
            except queue.Empty:
                yield json.dumps({"type": "heartbeat"}, ensure_ascii=False) + "\n"
                continue
            if item is None:
                break
            yield json.dumps(item, ensure_ascii=False) + "\n"

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.delete("/api/flows/{flow_id}")
def delete_flow(flow_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    with rt.db() as connection:
        row = connection.execute("SELECT id, case_id FROM flows WHERE id=? AND project_id=?", (flow_id, pid)).fetchone()
        if not row:
            raise HTTPException(404, "业务流不存在")
        case_id = row["case_id"]
        connection.execute(
            "UPDATE suites SET updated_at=? WHERE project_id=? AND id IN (SELECT suite_id FROM suite_cases WHERE case_id=?)",
            (rt.now(), pid, case_id),
        )
        connection.execute("DELETE FROM suite_cases WHERE case_id=?", (case_id,))
        connection.execute("DELETE FROM flows WHERE id=? AND project_id=?", (flow_id, pid))
        connection.execute("DELETE FROM cases WHERE id=? AND project_id=?", (case_id, pid))
    return {"deleted": True, "id": flow_id, "caseId": case_id}


@router.post("/api/flows/{flow_id}/duplicate")
def duplicate_flow(flow_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    with rt.db() as connection:
        row = connection.execute(
            """SELECT flows.*, cases.steps_json, cases.environment_id, cases.enabled, cases.priority
            FROM flows JOIN cases ON cases.id=flows.case_id
            WHERE flows.id=? AND flows.project_id=?""",
            (flow_id, pid),
        ).fetchone()
        if not row:
            raise HTTPException(404, "业务流不存在")
        new_flow_id, new_case_id = uuid.uuid4().hex[:12], uuid.uuid4().hex[:12]
        new_name = f"{row['name']} (副本)"[:160]
        steps = json.loads(row["steps_json"] or "[]")
        path = f"{len(steps)} 个接口步骤"
        now_ts = rt.now()
        connection.execute(
            "INSERT INTO flows(id,project_id,name,description,endpoint_ids_json,updated_at,case_id) VALUES(?,?,?,?,?,?,?)",
            (new_flow_id, pid, new_name, row["description"] or "", row["endpoint_ids_json"], now_ts, new_case_id),
        )
        connection.execute(
            """INSERT INTO cases(id,project_id,name,category,method,path,query_json,headers_json,expected_status,
            steps_json,environment_id,priority,enabled,updated_at) VALUES(?,?,?,?,?,?,'{}','{}',200,?,?,?,?,?)""",
            (new_case_id, pid, new_name, "业务流程", "FLOW", path, row["steps_json"], row["environment_id"],
             row["priority"] or "medium", row["enabled"], now_ts),
        )
    return {"id": new_flow_id, "caseId": new_case_id, "name": new_name}


@router.get("/api/flows")
def list_flows(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute(
            """SELECT flows.*,cases.steps_json,cases.environment_id,cases.enabled,cases.priority
            FROM flows JOIN cases ON cases.id=flows.case_id
            WHERE flows.project_id=?
            ORDER BY flows.updated_at DESC, flows.id""",
            (auth.project_id,),
        ).fetchall()
    return {"items": [flow_wire(row) for row in rows]}


def flow_wire(row):
    steps = json.loads(row["steps_json"] or "[]")
    endpoint_ids = json.loads(row["endpoint_ids_json"])
    if steps and all(step.get("endpointId") for step in steps):
        endpoint_ids = [step["endpointId"] for step in steps]
    return {"id": row["id"], "caseId": row["case_id"], "name": row["name"], "description": row["description"], "stepCount": len(steps),
            "updatedAt": row["updated_at"], "endpointIds": endpoint_ids,
            "endpointNames": [step.get("name") or step.get("path", "接口步骤") for step in steps],
            "environmentId": row["environment_id"], "enabled": bool(row["enabled"]),
            "priority": row["priority"], "steps": steps}


def validate_flow_steps(steps):
    names = set()
    output = []
    for index, raw_step in enumerate(steps, start=1):
        try:
            step = FlowStep.model_validate(raw_step)
        except ValidationError:
            raise HTTPException(400, f"第 {index} 步的请求配置或预期状态码无效") from None
        if not step.path.strip() or not re.fullmatch(r"[A-Z]+", step.method):
            raise HTTPException(400, f"请填写第 {index} 步的请求路径和请求方法")
        step.name = step.name.strip() or step.path
        if step.shopAction:
            kind = step.shopAction.kind
            if (step.method, step.path) != SHOP_ROUTES[kind]:
                raise HTTPException(400, f"第 {index} 步与商城造数规则的接口不匹配")
            implicit = {"select": {"flow.candidateId"}, "create": {"flow.orderRequestKey"}}.get(kind, set())
            missing = {v for v in request_variable_names(raw_step) if v.startswith("flow.") and v[5:] not in names} - implicit
            if missing:
                raise HTTPException(400, f'第 {index} 步缺少前置产出：{", ".join(sorted(missing))}')
            for name in output_names(step.shopAction.model_dump()):
                if name in names:
                    raise HTTPException(400, f"重复的造数变量：{name}")
                names.add(name)
        for capture in step.captures:
            capture.name = capture.name.strip()
            capture.pointer = capture.pointer.strip()
            if not VARIABLE_NAME.fullmatch(capture.name):
                raise HTTPException(400, f"第 {index} 步的提取变量名无效")
            if capture.name in names:
                raise HTTPException(400, f"流程变量名重复：{capture.name}")
            if not capture.pointer.startswith("/") or re.search(r"~(?![01])", capture.pointer):
                raise HTTPException(400, f"第 {index} 步的响应路径应为 JSON Pointer，例如 /data/id")
            names.add(capture.name)
        if step.assertions is not None:
            try:
                step.assertions = validate_assertions_payload(step.assertions)
            except ValueError as exc:
                raise HTTPException(400, f"第 {index} 步断言无效：{exc}") from None
        output.append(step.model_dump(exclude_none=True))
    if any(step.get("shopAction") for step in output):
        validate_order_steps(output)
    return output


def validate_order_steps(steps):
    actions = [s.get("shopAction") or {} for s in steps]
    count = sum(a.get("kind") == "select" for a in actions)
    sequence = ["address", "cart", "catalog", *(["select"] * count), *(["add"] * count), "create", "verify"]
    if actions[-1].get("kind") == "cancel":
        sequence.append("cancel")
    if not 1 <= count <= 10 or [a.get("kind") for a in actions] != sequence:
        raise HTTPException(400, "商城造数流程缺少依赖或步骤顺序无效")
    quantity = actions[0]["quantity"]
    for step, action in zip(steps, actions):
        kind, slot = action["kind"], action["slot"]
        if action["quantity"] != quantity or (kind in ("select", "add") and slot != sum(
                a["kind"] == kind for a in actions[:steps.index(step) + 1])):
            raise HTTPException(400, "商城造数的槽位或数量不一致")
        path_values = {"product_id": "${flow.candidateId}"} if kind == "select" else (
            {"order_no": "${flow.orderNo}"} if kind in ("verify", "cancel") else {})
        body = None
        if kind == "add":
            body = {"skuId": "${flow.skuId" + str(slot) + "}", "quantity": quantity}
        elif kind == "create":
            body = {"cartItemIds": ["${flow.cartItemId" + str(i) + "}" for i in range(1, count + 1)],
                    "addressId": "${flow.addressId}"}
        headers = step.get("headers") or {}
        if (step.get("pathValues", {}) != path_values or step.get("body") != body
                or step.get("query", {}) != ({"page": 1} if kind == "catalog" else {})
                or (headers and (kind != "create" or headers != {"Idempotency-Key": "${flow.orderRequestKey}"}))
                or step.get("captures") or step.get("authOverride") or step.get("expectedBusinessCodes") != [0]
                or not 200 <= step["expectedStatus"] < 300):
            raise HTTPException(400, "商城造数步骤必须使用同一账号和本轮产生的数据，并校验成功响应")


@router.post("/api/flows")
def create_flow(body: FlowRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return save_flow(body, project_id=auth.project_id)


@router.put("/api/flows/{flow_id}")
def update_flow(flow_id: str, body: FlowRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return save_flow(body, flow_id, project_id=auth.project_id)


def save_flow(body: FlowRequest, flow_id: str | None = None, *, project_id: str = "default"):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "流程名称不能为空")
    shop_managed = bool(body.steps and any(step.get("shopAction") for step in body.steps))
    if body.steps is not None and len(body.steps) != len(body.endpointIds) and not shop_managed:
        raise HTTPException(400, "流程步骤与所选接口数量不一致")
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = None
        if flow_id:
            current = connection.execute("SELECT case_id FROM flows WHERE id=? AND project_id=?", (flow_id, project_id)).fetchone()
            if not current:
                raise HTTPException(404, "业务流不存在")
        if body.environmentId is not None and not connection.execute(
            "SELECT 1 FROM environments WHERE id=? AND project_id=?", (body.environmentId, project_id)
        ).fetchone():
            raise HTTPException(400, "所选用例环境不存在")
        rows = connection.execute(
            f"SELECT * FROM endpoints WHERE project_id=? AND id IN ({','.join('?' for _ in body.endpointIds)})",
            [project_id, *body.endpointIds],
        ).fetchall()
        by_id = {row["id"]: decode_endpoint(row) for row in rows}
        if shop_managed:
            step_ids = list(dict.fromkeys(step.get("endpointId") for step in body.steps))
            if any(not item for item in step_ids) or set(step_ids) != set(body.endpointIds):
                raise HTTPException(400, "商城业务流接口与步骤来源不一致")
            specs = set()
            for step in body.steps:
                endpoint = by_id.get(step["endpointId"])
                if not endpoint:
                    raise HTTPException(404, f"接口不存在：{step['endpointId']}")
                action = step.get("shopAction") or {}
                if (endpoint["method"], endpoint["path"]) != SHOP_ROUTES.get(action.get("kind")):
                    raise HTTPException(400, "造数规则引用的接口与实际接口文档不一致")
                specs.add(endpoint["specId"])
            if len(specs) != 1:
                raise HTTPException(400, "商城业务流的接口必须来自同一份接口文档")
            steps = validate_flow_steps(body.steps)
        else:
            defaults = []
            for endpoint_id in body.endpointIds:
                endpoint = by_id.get(endpoint_id)
                if not endpoint:
                    raise HTTPException(404, f"接口不存在：{endpoint_id}")
                defaults.append(step_from_endpoint(endpoint))
            steps = validate_flow_steps([
                {**default, **settings} for default, settings in zip(defaults, body.steps)
            ] if body.steps is not None else defaults)
        updated_at = rt.now()
        path = f"{len(steps)} 个接口步骤"
        encoded = json.dumps(steps, ensure_ascii=False)
        endpoint_ids = json.dumps([step["endpointId"] for step in steps] if steps and all(step.get("endpointId") for step in steps) else body.endpointIds)
        if current:
            case_id = current["case_id"]
            enabled_param = (1 if body.enabled else 0) if body.enabled is not None else None
            connection.execute("UPDATE flows SET name=?,description=COALESCE(?,description),endpoint_ids_json=?,updated_at=? WHERE id=? AND project_id=?",
                               (name, body.description, endpoint_ids, updated_at, flow_id, project_id))
            connection.execute("""UPDATE cases SET name=?,path=?,steps_json=?,environment_id=?,
                priority=COALESCE(?,priority),enabled=COALESCE(?,enabled),updated_at=? WHERE id=? AND project_id=?""",
                (name, path, encoded, body.environmentId, body.priority, enabled_param, updated_at, case_id, project_id))
        else:
            flow_id, case_id = uuid.uuid4().hex[:12], uuid.uuid4().hex[:12]
            connection.execute("INSERT INTO flows(id,project_id,name,description,endpoint_ids_json,updated_at,case_id) VALUES(?,?,?,?,?,?,?)",
                               (flow_id, project_id, name, body.description or "", endpoint_ids, updated_at, case_id))
            connection.execute("""INSERT INTO cases(id,project_id,name,category,method,path,query_json,headers_json,expected_status,
                steps_json,environment_id,priority,enabled,updated_at) VALUES(?,?,?,?,?,?,'{}','{}',200,?,?,?,?,?)""",
                (case_id, project_id, name, "业务流程", "FLOW", path, encoded, body.environmentId,
                 body.priority or "medium", 1 if body.enabled is not False else 0, updated_at))
    return {"id": flow_id, "caseId": case_id, "stepCount": len(steps)}


class SuiteRequest(BaseModel):
    name: str
    kind: Literal["smoke", "regression", "module", "custom"] = "custom"
    description: str = ""
    caseIds: list[str] = Field(default_factory=list, max_length=2000)


def suite_case_ids(connection, suite_id):
    return [row["case_id"] for row in connection.execute(
        "SELECT case_id FROM suite_cases WHERE suite_id=? ORDER BY position", (suite_id,)
    )]


def suite_wire(row, case_ids):
    return {"id": row["id"], "name": row["name"], "kind": row["kind"], "description": row["description"],
            "caseIds": case_ids, "updatedAt": row["updated_at"]}


@router.get("/api/suites")
def list_suites(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        rows = connection.execute("SELECT * FROM suites WHERE project_id=? ORDER BY updated_at DESC,id", (auth.project_id,)).fetchall()
        return {"items": [suite_wire(row, suite_case_ids(connection, row["id"])) for row in rows]}


@router.post("/api/suites")
def create_suite(body: SuiteRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return save_suite(body, project_id=auth.project_id)


@router.put("/api/suites/{suite_id}")
def update_suite(suite_id: str, body: SuiteRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return save_suite(body, suite_id, project_id=auth.project_id)


def save_suite(body: SuiteRequest, suite_id: str | None = None, *, project_id: str = "default"):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "套件名称不能为空")
    case_ids = list(dict.fromkeys(body.caseIds))
    with rt.db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM suites WHERE project_id=? AND lower(name)=lower(?) AND id<>?",
            (project_id, name, suite_id or ""),
        ).fetchone():
            raise HTTPException(409, "该套件名称已存在")
        if case_ids:
            placeholders = ",".join("?" for _ in case_ids)
            count = connection.execute(
                f"SELECT COUNT(*) FROM cases WHERE project_id=? AND id IN ({placeholders})", [project_id, *case_ids]
            ).fetchone()[0]
            if count != len(case_ids):
                raise HTTPException(400, "部分用例已不存在，请刷新用例列表")
        values = (name, body.kind, body.description.strip(), rt.now())
        if suite_id:
            updated = connection.execute("UPDATE suites SET name=?,kind=?,description=?,updated_at=? WHERE id=? AND project_id=?",
                                         (*values, suite_id, project_id))
            if not updated.rowcount:
                raise HTTPException(404, "测试套件不存在")
            connection.execute("DELETE FROM suite_cases WHERE suite_id=?", (suite_id,))
        else:
            suite_id = uuid.uuid4().hex[:12]
            connection.execute("INSERT INTO suites(project_id,name,kind,description,updated_at,id) VALUES(?,?,?,?,?,?)",
                               (project_id, *values, suite_id))
        connection.executemany("INSERT INTO suite_cases(suite_id,case_id,position) VALUES(?,?,?)",
                               [(suite_id, case_id, index) for index, case_id in enumerate(case_ids)])
        row = connection.execute("SELECT * FROM suites WHERE id=? AND project_id=?", (suite_id, project_id)).fetchone()
    return suite_wire(row, case_ids)


@router.delete("/api/suites/{suite_id}")
def delete_suite(suite_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    with rt.db() as connection:
        if not connection.execute("SELECT 1 FROM suites WHERE id=? AND project_id=?", (suite_id, auth.project_id)).fetchone():
            raise HTTPException(404, "测试套件不存在")
        connection.execute("DELETE FROM suite_cases WHERE suite_id=?", (suite_id,))
        connection.execute("DELETE FROM suites WHERE id=? AND project_id=?", (suite_id, auth.project_id))
    return {"id": suite_id}

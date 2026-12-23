"""Test cases, drafts, and local/AI case generation routes."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..ai_connection import AiConnection
from ..pytest_harness.assertions import validate_assertions_payload
from ..security import AuthContext, require_project
from ..services.execution import request_contract
from ..services.openapi import (
    NO_SAMPLE, build_cases, case_for, decode_endpoint, positive_status,
)
from .flows import validate_flow_steps
from .providers import resolve_ai_connection

router = APIRouter()


def case_wire(row) -> dict[str, Any]:
    return {"id": row["id"], "name": row["name"], "category": row["category"], "method": row["method"],
            "priority": row["priority"], "environmentId": row["environment_id"], "updatedAt": row["updated_at"],
            "path": row["path"], "expectedStatus": row["expected_status"], "enabled": bool(row["enabled"]),
            "endpointId": row["endpoint_id"] or "", "query": json.loads(row["query_json"] or "{}"),
            "pathValues": json.loads(row["path_values_json"] or "{}"), "headers": json.loads(row["headers_json"] or "{}"),
            "body": json.loads(row["body_json"]) if row["body_json"] is not None else None,
            "authOverride": row["auth_override"], "steps": json.loads(row["steps_json"]) if row["steps_json"] else None,
            "assertions": json.loads(row["assertions_json"] or "[]") if "assertions_json" in row.keys() else []}


def case_draft_wire(row) -> dict[str, Any]:
    return {
        "id": row["id"], "batchId": row["batch_id"], "name": row["name"], "category": row["category"],
        "priority": row["priority"], "method": row["method"], "path": row["path"],
        "expectedStatus": row["expected_status"], "enabled": bool(row["enabled"]),
        "endpointId": row["endpoint_id"] or "", "environmentId": row["environment_id"],
        "status": row["status"], "runId": row["run_id"], "promotedCaseId": row["promoted_case_id"],
        "failureReason": row["failure_reason"], "createdAt": row["created_at"], "updatedAt": row["updated_at"],
        "query": json.loads(row["query_json"] or "{}"), "pathValues": json.loads(row["path_values_json"] or "{}"),
        "headers": json.loads(row["headers_json"] or "{}"),
        "body": json.loads(row["body_json"]) if row["body_json"] is not None else None,
        "authOverride": row["auth_override"], "steps": json.loads(row['steps_json'] or 'null'),
        "assertions": json.loads(row["assertions_json"] or "[]") if "assertions_json" in row.keys() else [],
    }


@router.get("/api/cases")
def list_cases(verification: bool = False, auth: AuthContext = require_project("viewer", token_scope="read")):
    pid = auth.project_id
    with rt.db() as connection:
        rows = connection.execute("SELECT * FROM cases WHERE project_id=? ORDER BY category,name", (pid,)).fetchall()
        items = [case_wire(row) for row in rows]
        if verification and items:
            # Only read identifiers and verdicts. Never send request or response bodies in the list.
            latest_verdict: dict[str, tuple[str, str, str]] = {}
            run_rows = connection.execute(
                """SELECT id, started_at, results_json FROM runs
                WHERE project_id=? AND status IN ('passed', 'failed', 'error')
                ORDER BY started_at DESC, id DESC""",
                (pid,),
            ).fetchall()
            for run_row in run_rows:
                try:
                    results = json.loads(run_row["results_json"] or "[]")
                except (TypeError, ValueError):
                    continue
                if not isinstance(results, list):
                    continue
                for entry in results:
                    if not isinstance(entry, dict):
                        continue
                    case_id = entry.get("id")
                    if case_id and case_id not in latest_verdict:
                        latest_verdict[str(case_id)] = (
                            str(entry.get("outcome") or ""),
                            run_row["id"],
                            run_row["started_at"],
                        )
            promoted_rows = connection.execute(
                "SELECT promoted_case_id, run_id, updated_at FROM case_drafts WHERE project_id=? AND status='promoted' AND promoted_case_id IS NOT NULL",
                (pid,),
            ).fetchall()
            promoted_at = {(row["promoted_case_id"], row["run_id"]): row["updated_at"] for row in promoted_rows}
            updated_by_id = {row["id"]: row["updated_at"] for row in rows}
            verified_ids: set[str] = set()
            for case_id, (outcome, run_id, started_at) in latest_verdict.items():
                if outcome != "passed" or case_id not in updated_by_id:
                    continue
                case_updated = updated_by_id[case_id]
                draft_updated = promoted_at.get((case_id, run_id))
                if (
                    case_updated is None
                    or case_updated <= started_at
                    or (draft_updated is not None and case_updated <= draft_updated)
                ):
                    verified_ids.add(case_id)
            for item in items:
                item["verified"] = item["id"] in verified_ids
    return {"items": items}


@router.get("/api/case-drafts")
def list_case_drafts(batchId: str | None = None, status: str | None = None, auth: AuthContext = require_project("viewer", token_scope="read")):
    clauses = ["project_id=?"]
    parameters: list[Any] = [auth.project_id]
    if batchId:
        clauses.append("batch_id=?")
        parameters.append(batchId)
    if status:
        clauses.append("status=?")
        parameters.append(status)
    where = f" WHERE {' AND '.join(clauses)}"
    with rt.db() as connection:
        rows = connection.execute(
            f"SELECT * FROM case_drafts{where} ORDER BY created_at DESC, name LIMIT 200",
            parameters,
        ).fetchall()
    return {"items": [case_draft_wire(row) for row in rows]}


class CaseDeleteRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)


def delete_cases(case_ids: list[str], *, project_id: str = "default") -> dict[str, Any]:
    ids = list(dict.fromkeys(str(case_id).strip() for case_id in case_ids if str(case_id).strip()))
    if not ids:
        raise HTTPException(400, "请选择要删除的测试用例")
    placeholders = ",".join("?" for _ in ids)
    with rt.db() as connection:
        existing = connection.execute(
            f"SELECT id FROM cases WHERE project_id=? AND id IN ({placeholders})", [project_id, *ids]
        ).fetchall()
        existing_ids = [row["id"] for row in existing]
        if not existing_ids:
            raise HTTPException(404, "测试用例不存在")
        existing_placeholders = ",".join("?" for _ in existing_ids)
        # Keep suite membership and timestamps consistent on both PostgreSQL and SQLite.
        connection.execute(
            f"""UPDATE suites SET updated_at=?
            WHERE project_id=? AND id IN (SELECT suite_id FROM suite_cases WHERE case_id IN ({existing_placeholders}))""",
            [rt.now(), project_id, *existing_ids],
        )
        connection.execute(f"DELETE FROM suite_cases WHERE case_id IN ({existing_placeholders})", existing_ids)
        # Flow cases have a separate catalog row; remove it with the executable case.
        connection.execute(f"DELETE FROM flows WHERE project_id=? AND case_id IN ({existing_placeholders})", [project_id, *existing_ids])
        connection.execute(f"DELETE FROM cases WHERE project_id=? AND id IN ({existing_placeholders})", [project_id, *existing_ids])
    return {"count": len(existing_ids), "ids": existing_ids}


@router.delete("/api/cases")
def delete_case_batch(body: CaseDeleteRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return delete_cases(body.ids, project_id=auth.project_id)


@router.delete("/api/cases/{case_id}")
def delete_case(case_id: str, auth: AuthContext = require_project("qa", token_scope="write")):
    return delete_cases([case_id], project_id=auth.project_id)


AI_ATTACHMENT_MAX_BYTES = 32 * 1024
AI_ENDPOINT_SELECTION_LIMIT = 16
AGENT_CASE_DRAFT_LIMIT = 20


class TextAttachment(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1, max_length=AI_ATTACHMENT_MAX_BYTES)


def attachment_payload(attachment: TextAttachment | None) -> dict[str, str] | None:
    if attachment is None:
        return None
    try:
        if (attachment.name.strip() and attachment.text.strip() and "\x00" not in attachment.text
                and len(attachment.text.encode("utf-8")) <= AI_ATTACHMENT_MAX_BYTES):
            return attachment.model_dump()
    except UnicodeError:
        pass
    raise HTTPException(400, "请选择 32 KB 以内的非空 UTF-8 文本文件")


class GenerateRequest(BaseModel):
    endpointIds: list[str] = Field(default_factory=list)
    categories: list[str]
    datasetIds: list[str] = Field(default_factory=list)
    llm: AiConnection | None = None
    useServerAi: bool = False
    extraConditions: str = Field(default="", max_length=2000)
    attachment: TextAttachment | None = None
    endpointOverrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    replaceExisting: bool = True


def load_create_testcase_prompt() -> str:
    try:
        prompt = rt.CREATE_TESTCASE_PROMPT.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise ValueError("无法读取用例生成提示词，请检查 backend/prompts/create_testcase.md") from None
    if not prompt:
        raise ValueError("用例生成提示词为空，请检查 backend/prompts/create_testcase.md")
    return prompt


def generation_response(config: AiConnection, instruction: dict[str, Any], invalid_message: str) -> dict[str, Any]:
    content = rt.complete(config, json.dumps(instruction, ensure_ascii=False))
    try:
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.I)
        result = json.loads(content)
    except ValueError:
        raise ValueError(invalid_message) from None
    if not isinstance(result, dict):
        raise ValueError(invalid_message)
    return result


def select_generation_endpoints(
    config: AiConnection,
    prompt: str,
    user_context: dict[str, Any],
    *,
    planning=None,
    project_id: str = "default",
) -> list[str]:
    with rt.db() as connection:
        rows = connection.execute(
            """SELECT e.id, e.spec_id, e.method, e.path, e.summary, e.operation_id, e.tags_json, s.title
            FROM endpoints AS e LEFT JOIN specs AS s ON s.id=e.spec_id
            WHERE e.project_id=?
            ORDER BY e.path, e.method, e.id""",
            (project_id,),
        ).fetchall()
    if not rows:
        raise HTTPException(404, "项目还没有接口，请先导入接口文档")
    catalog = [{"id": row["id"], **({'specId': row['spec_id']} if planning is not None else {}),
                "method": row["method"], "path": row["path"], "summary": row["summary"][:250],
                "operationId": row["operation_id"], "tags": json.loads(row["tags_json"]), "source": row["title"]}
               for row in rows]
    invalid_message = "模型未返回有效的接口匹配结果，请重试或手动选择接口"
    schema = {"endpointIds": ["原样使用接口目录中的 id；无明确匹配时返回空数组"]}
    if planning is not None:
        schema['executionMode'] = 'independent 或 flow。用户明确要求业务流程、串联、依次执行或前置成功后继续时选 flow，endpointIds 按执行顺序返回。'
        schema['orderFlow'] = ('普通独立用例为 null。需要真实商品、加购、创建并验证待支付订单时返回 '
            '{"products":不同商品数(默认1),"quantity":每种数量(默认1),"cancelAfterCheck":是否明确要求验后取消}。'
            '选择同一商城文档的接口，包含 POST /api/orders。未支持的额外业务条件、不同商品数量不相同、支付或负向流程返回 {"unsupported":true}。')
    result = generation_response(config, {
        "stage": "selectEndpoints",
        "instructions": prompt,
        "endpointCatalog": catalog,
        "maxEndpoints": AI_ENDPOINT_SELECTION_LIMIT,
        "outputSchema": schema,
        "userContext": user_context,
    }, invalid_message)
    proposed = result.get("endpointIds")
    if not isinstance(proposed, list):
        raise ValueError(invalid_message)
    existing = {row["id"] for row in rows}
    matched = list(dict.fromkeys(item for item in proposed if isinstance(item, str) and item in existing))
    if not matched:
        raise HTTPException(422, "没有找到与需求明确匹配的接口，请补充模块、操作或接口路径，也可以手动选择接口")
    if len(matched) > AI_ENDPOINT_SELECTION_LIMIT and not (planning is not None and result.get('orderFlow')):
        raise HTTPException(422, "需求匹配的接口过多，请缩小描述范围或手动选择接口")
    if planning is not None:
        if result.get('executionMode') not in (None, 'independent', 'flow'):
            raise ValueError(invalid_message)
        planning['orderFlow'] = result.get('orderFlow')
        planning['executionMode'] = result.get('executionMode')
    return matched


def generate_with_llm(endpoints: list[dict[str, Any]], categories: list[str], config: AiConnection, *,
                      prompt: str, user_context: dict[str, Any]) -> list[dict[str, Any]]:
    invalid_message = "模型未返回有效用例列表，请检查模型输出格式或选择 Schema 规则生成"
    result = generation_response(config, {
        "stage": "generateCases",
        "instructions": prompt,
        "allowedCategories": categories,
        "outputSchema": {"items": [{"endpointId": "原样使用输入中的 id", "name": "用例名称", "category": "允许类型之一", "query": {}, "body": None, "expectedStatus": 200}]},
        "endpoints": [{key: value for key, value in item.items()
                       if key in {"id", "method", "path", "summary", "security", "params", "body", "responses"}} for item in endpoints],
        "userContext": user_context,
    }, invalid_message)
    raw_items = result.get("items")
    if not isinstance(raw_items, list):
        raise ValueError(invalid_message)
    by_id = {endpoint["id"]: endpoint for endpoint in endpoints}
    generated = []
    allowed = {"正向场景", "参数校验", "权限校验", "异常处理"}
    for item in raw_items[:500]:
        if not isinstance(item, dict):
            continue
        endpoint = by_id.get(str(item.get("endpointId", "")))
        category = str(item.get("category", ""))
        if not endpoint or category not in categories or category not in allowed:
            continue
        try:
            expected = int(item.get("expectedStatus", positive_status(endpoint)))
        except (TypeError, ValueError):
            expected = positive_status(endpoint)
        if not 100 <= expected <= 599:
            expected = positive_status(endpoint)
        if category == '正向场景' and any(isinstance(v, dict) and v.get('x-success-schema') for v in endpoint['responses'].values()):
            if not endpoint['responses'].get(str(expected), {}).get('x-success-schema'):
                expected = positive_status(endpoint)
        schema = (endpoint.get("body") or {}).get("schema")
        body = item.get("body")
        if schema and category in {"正向场景", "权限校验"}:
            body = sample_value(schema, body if body is not None else NO_SAMPLE)
        query = item.get("query") if isinstance(item.get("query"), dict) else {}
        generated.append(case_for(endpoint, str(item.get("name") or f"{endpoint['summary']} - {category}")[:160], category,
                                  expected, body=body, query={str(k): "" if v is None else str(v) for k, v in query.items()},
                                  auth_override="none" if category == "权限校验" else None))
    if not generated:
        raise ValueError("模型未返回可用用例，请检查模型输出格式或选择 Schema 规则生成")
    return generated


@router.post("/api/cases/generate")
def generate_cases(body: GenerateRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    llm_config = body.llm
    if llm_config is None and body.useServerAi:
        with rt.db() as connection:
            llm_config = resolve_ai_connection(connection, pid, None)
        if llm_config is None:
            raise HTTPException(400, "服务端尚未配置默认 AI 模型，请在「接入 AI」配置")
    elif llm_config is not None:
        with rt.db() as connection:
            llm_config = resolve_ai_connection(connection, pid, llm_config)
    attachment = None
    if llm_config:
        attachment = attachment_payload(body.attachment)
    elif body.extraConditions.strip() or body.attachment:
        raise HTTPException(400, "补充条件和附件仅在使用 AI 生成时有效")
    auto_select = not body.endpointIds
    extra_conditions = body.extraConditions.strip()
    if auto_select and not (llm_config and (extra_conditions or attachment)):
        raise HTTPException(400, "请选择至少一个接口，或启用 AI 并填写本轮补充条件或上传参考文件")
    allowed = {"正向场景", "参数校验", "权限校验", "异常处理"}
    categories = [item for item in body.categories if item in allowed]
    if not categories:
        raise HTTPException(400, "请选择至少一个生成场景")
    endpoint_ids = body.endpointIds
    user_context = {"extraConditions": extra_conditions, "attachment": attachment}
    try:
        prompt = load_create_testcase_prompt() if llm_config else ""
        if auto_select and llm_config:
            endpoint_ids = select_generation_endpoints(llm_config, prompt, user_context, project_id=pid)
    except ValueError as error:
        raise HTTPException(502, str(error)) from error
    overrides = {} if auto_select else body.endpointOverrides
    with rt.db() as connection:
        rows = connection.execute(
            f"SELECT * FROM endpoints WHERE project_id=? AND id IN ({','.join('?' for _ in endpoint_ids)})",
            [pid, *endpoint_ids],
        ).fetchall()
        if not rows:
            raise HTTPException(404, "没有找到选中的接口")
        # Keep the order proposed for the business scenario, rather than the SQL row order.
        rows_by_id = {row["id"]: row for row in rows}
        selected = list(dict.fromkeys(id_ for id_ in endpoint_ids if id_ in rows_by_id))
        selected_endpoints = []
        for endpoint_id in selected:
            endpoint = decode_endpoint(rows_by_id[endpoint_id])
            override = overrides.get(endpoint_id)
            if isinstance(override, dict):
                if isinstance(override.get("path"), str) and override["path"].startswith("/"):
                    endpoint["path"] = override["path"]
                params = override.get("params")
                if isinstance(params, list):
                    endpoint["params"] = [
                        item for item in params
                        if isinstance(item, dict) and item.get("name") and item.get("in") in {"path", "query", "header", "cookie"}
                    ]
                if "body" in override:
                    request_body = override["body"]
                    endpoint["body"] = request_body if isinstance(request_body, dict) else None
            selected_endpoints.append(endpoint)
        dataset_rows = []
        if body.datasetIds:
            dataset_rows = connection.execute(
                f"SELECT name,rows_json FROM datasets WHERE project_id=? AND id IN ({','.join('?' for _ in body.datasetIds)})",
                [pid, *body.datasetIds],
            ).fetchall()
    try:
        if llm_config:
            generated = generate_with_llm(selected_endpoints, categories, llm_config,
                                          prompt=prompt, user_context=user_context)
        else:
            generated = [case for endpoint in selected_endpoints for case in build_cases(endpoint, categories)]
    except ValueError as error:
        raise HTTPException(502, str(error)) from error
    endpoint_by_id = {endpoint["id"]: endpoint for endpoint in selected_endpoints}
    positive_cases = [item for item in generated if item["category"] == "正向场景"]
    for dataset in dataset_rows:
        for row_index, data_row in enumerate(json.loads(dataset["rows_json"])[:100]):
            if not isinstance(data_row, dict):
                continue
            label = data_row.get("case") or data_row.get("name") or str(row_index + 1)
            body_data = data_row.get("body") if isinstance(data_row.get("body"), dict) else data_row
            query_data = data_row.get("query") if isinstance(data_row.get("query"), dict) else {}
            for base_case in positive_cases:
                variant = {**base_case, "id": uuid.uuid4().hex[:12],
                           "name": f"{base_case['name']} · {dataset['name']} / {label}"[:180],
                           "query": {**base_case["query"], **{str(k): str(v) for k, v in query_data.items()}}}
                if isinstance(body_data, dict):
                    base_body = base_case.get("body") if isinstance(base_case.get("body"), dict) else {}
                    overlay = {key: value for key, value in body_data.items() if key not in {"case", "name", "query", "body"}}
                    schema = (endpoint_by_id[base_case["endpointId"]].get("body") or {}).get("schema")
                    combined = {**base_body, **overlay}
                    variant["body"] = sample_value(schema, combined) if schema else combined
                generated.append(variant)
                if len(generated) >= 500:
                    break
            if len(generated) >= 500:
                break
        if len(generated) >= 500:
            break
    with rt.db() as connection:
        if body.replaceExisting and not auto_select:
            connection.execute(
                f"DELETE FROM cases WHERE project_id=? AND endpoint_id IN ({','.join('?' for _ in selected)})",
                [pid, *selected],
            )
        for item in generated:
            definition = endpoint_by_id[item["endpointId"]]
            custom_definition = ({"method": definition["method"], "path": definition["path"],
                                  "contract": request_contract(definition["params"], definition.get("body"))}
                                 if isinstance(overrides.get(item["endpointId"]), dict) else None)
            connection.execute("""INSERT INTO cases(id,project_id,name,category,endpoint_id,method,path,query_json,path_values_json,headers_json,body_json,expected_status,enabled,auth_override,updated_at,request_definition_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["id"], pid, item["name"], item["category"], item["endpointId"], item["method"], item["path"],
                 json.dumps(item["query"], ensure_ascii=False), json.dumps(item["pathValues"], ensure_ascii=False), json.dumps(item["headers"], ensure_ascii=False),
                 json.dumps(item["body"], ensure_ascii=False) if item["body"] is not None else None,
                 item["expectedStatus"], 1, item["authOverride"], rt.now(),
                 json.dumps(custom_definition, ensure_ascii=False) if custom_definition else None))
    result = {"count": len(generated), "mode": "ai" if llm_config else "rules"}
    if auto_select:
        result["endpointCount"] = len({item["endpointId"] for item in generated})
    return result


class CaseUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    priority: Literal["important", "high", "medium", "low"] = "medium"
    environmentId: str | None = None
    method: str | None = None
    path: str | None = None
    expectedStatus: int | None = None
    enabled: bool | None = None
    query: dict[str, Any] | None = None
    pathValues: dict[str, Any] | None = None
    headers: dict[str, Any] | None = None
    body: Any = None
    authOverride: str | None = None
    steps: list[dict[str, Any]] | None = None
    assertions: list[dict[str, Any]] | None = None


@router.patch("/api/cases/{case_id}")
def update_case(case_id: str, body: CaseUpdate, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(400, "没有可保存的修改")
    for field in ("name", "category", "method", "path"):
        if field in changes:
            changes[field] = str(changes[field] or "").strip()
            if not changes[field]:
                raise HTTPException(400, f"{field} 不能为空")
    if "method" in changes:
        changes["method"] = changes["method"].upper()
    if "expectedStatus" in changes and (changes["expectedStatus"] is None or not 100 <= changes["expectedStatus"] <= 599):
        raise HTTPException(400, "预期状态码必须在 100 到 599 之间")
    if changes.get("authOverride") not in (None, "none"):
        raise HTTPException(400, "认证覆盖仅支持 none 或跟随当前环境")
    if "assertions" in changes:
        try:
            changes["assertions"] = validate_assertions_payload(changes["assertions"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    columns = {
        "name": "name", "category": "category", "priority": "priority", "method": "method", "path": "path",
        "expectedStatus": "expected_status", "enabled": "enabled", "authOverride": "auth_override",
        "environmentId": "environment_id",
    }
    json_columns = {
        "query": "query_json", "pathValues": "path_values_json", "headers": "headers_json",
        "body": "body_json", "steps": "steps_json", "assertions": "assertions_json",
    }
    with rt.db() as connection:
        current = connection.execute("SELECT * FROM cases WHERE id=? AND project_id=?", (case_id, pid)).fetchone()
        if not current:
            raise HTTPException(404, "测试用例不存在")
        if changes.get("environmentId") is not None and not connection.execute(
            "SELECT 1 FROM environments WHERE id=? AND project_id=?", (changes["environmentId"], pid)
        ).fetchone():
            raise HTTPException(400, "所选用例环境不存在")
        if current["method"] == "FLOW" and changes.get("method", "FLOW") != "FLOW":
            raise HTTPException(400, "业务流程用例的方法不能修改")
        if current["method"] == "FLOW" and "steps" in changes:
            if not changes["steps"]:
                raise HTTPException(400, "业务流程步骤不能为空")
            changes["steps"] = validate_flow_steps(changes["steps"])
            changes["path"] = f"{len(changes['steps'])} 个接口步骤"

        assignments = []
        values = []
        for field, column in columns.items():
            if field not in changes:
                continue
            value = changes[field]
            if field == "enabled":
                value = 1 if value else 0
            assignments.append(f"{column}=?")
            values.append(value)
        for field, column in json_columns.items():
            if field not in changes:
                continue
            value = changes[field]
            if field == "body" and value is None:
                encoded = None
            elif field == "steps" and value is None:
                encoded = None
            else:
                encoded = json.dumps(value, ensure_ascii=False)
            assignments.append(f"{column}=?")
            values.append(encoded)
        if not assignments:
            raise HTTPException(400, "没有可保存的修改")
        updated_at = rt.now()
        connection.execute(f"UPDATE cases SET {','.join(assignments)},updated_at=? WHERE id=? AND project_id=?", (*values, updated_at, case_id, pid))
        if current["method"] == "FLOW":
            connection.execute("UPDATE flows SET name=?,updated_at=? WHERE case_id=? AND project_id=?",
                               (changes.get("name", current["name"]), updated_at, case_id, pid))
        updated = connection.execute("SELECT * FROM cases WHERE id=? AND project_id=?", (case_id, pid)).fetchone()
    return case_wire(updated)

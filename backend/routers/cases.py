"""Test cases, drafts, and local/AI case generation routes."""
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
from pydantic import BaseModel, Field

from ..runtime import rt
from ..ai_connection import AiConnection
from ..project_memory import load_project_memories
from ..pytest_harness.assertions import validate_assertions_payload
from ..security import AuthContext, require_project
from ..services.dependencies import extract_response_fields
from ..services.execution import request_contract
from ..services.openapi import (
    NO_SAMPLE, build_cases, case_for, decode_endpoint, documented_error_scenarios, positive_status,
    response_business_codes, sample_value,
)
from .flows import validate_flow_steps
from .providers import resolve_ai_connection
from .workspace_state import format_spec_rules_for_prompt, load_project_spec_rules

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
    supervisorGuard: bool = True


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
    on_progress: Callable[[int, str, str], None] | None = None,
) -> list[str]:
    with rt.db() as connection:
        rows = connection.execute(
            """SELECT e.id, e.spec_id, e.method, e.path, e.summary, e.operation_id, e.tags_json, s.title, s.source_type
            FROM endpoints AS e LEFT JOIN specs AS s ON s.id=e.spec_id
            WHERE e.project_id=?
            ORDER BY e.path, e.method, e.id""",
            (project_id,),
        ).fetchall()
    if not rows:
        raise HTTPException(404, "项目还没有接口，请先导入接口文档")

    def build_catalog(source_rows):
        return [{"id": row["id"], **({'specId': row['spec_id']} if planning is not None else {}),
                 "method": row["method"], "path": row["path"], "summary": row["summary"][:250],
                 "operationId": row["operation_id"], "tags": json.loads(row["tags_json"]), "source": row["title"]}
                for row in source_rows]

    invalid_message = "模型未返回有效的接口匹配结果，请重试或手动选择接口"
    schema = {"endpointIds": ["原样使用接口目录中的 id；无明确匹配时返回空数组"]}
    if planning is not None:
        schema['executionMode'] = 'independent 或 flow。用户明确要求业务流程、串联、依次执行或前置成功后继续时选 flow，endpointIds 按执行顺序返回。'
        schema['orderFlow'] = ('普通独立用例为 null。需要真实商品、加购、创建并验证待支付订单时返回 '
            '{"products":不同商品数(默认1),"quantity":每种数量(默认1),"cancelAfterCheck":是否明确要求验后取消}。'
            '选择同一商城文档的接口，包含 POST /api/orders。未支持的额外业务条件、不同商品数量不相同、支付或负向流程返回 {"unsupported":true}。')

    def run_selection(source_rows):
        res = generation_response(config, {
            "stage": "selectEndpoints",
            "instructions": prompt,
            "endpointCatalog": build_catalog(source_rows),
            "maxEndpoints": AI_ENDPOINT_SELECTION_LIMIT,
            "outputSchema": schema,
            "userContext": user_context,
        }, invalid_message)
        proposed_ids = res.get("endpointIds")
        if not isinstance(proposed_ids, list):
            raise ValueError(invalid_message)
        valid_ids = {row["id"] for row in source_rows}
        return res, list(dict.fromkeys(item for item in proposed_ids if isinstance(item, str) and item in valid_ids))

    if on_progress:
        on_progress(22, "select_endpoints", f"正在调用 AI 从 {len(rows)} 个接口目录中匹配目标接口…")
    result, matched = run_selection(rows)
    non_sample_rows = [row for row in rows if row["source_type"] != "sample"]
    has_sample_and_real = bool(non_sample_rows) and len(non_sample_rows) < len(rows)
    if not matched and has_sample_and_real:
        if on_progress:
            on_progress(38, "select_endpoints_retry", f"存在演示文档同名接口，正在基于 {len(non_sample_rows)} 个真实导入接口重新匹配…")
        # Retry once against real imported endpoints only when demo sample specs caused ambiguity.
        result, matched = run_selection(non_sample_rows)
    if matched and has_sample_and_real:
        # Prefer real imported endpoints over colliding demo sample endpoints with identical method+path.
        row_by_id = {row["id"]: row for row in rows}
        real_keys = {(row_by_id[eid]["method"], row_by_id[eid]["path"]) for eid in matched if row_by_id[eid]["source_type"] != "sample"}
        matched = [
            eid for eid in matched
            if row_by_id[eid]["source_type"] != "sample" or (row_by_id[eid]["method"], row_by_id[eid]["path"]) not in real_keys
        ]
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


_INTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("nonexistent", re.compile(r"不存在|未注册|已删除|not.?exist|nonexistent|unknown.?user", re.I)),
    ("wrong_password", re.compile(r"密码错误|错误密码|口令错误|wrong.?pass|invalid.?pass", re.I)),
    ("disabled", re.compile(r"禁用|停用|status\s*=\s*0|disabled", re.I)),
    ("locked", re.compile(r"锁定|冻结|locked", re.I)),
    ("invalid_json", re.compile(r"json.{0,6}(?:语法|格式|非法|无效)|(?:非法|无效).{0,6}json|malformed.?json", re.I)),
    ("multipart", re.compile(r"multipart|解析请求体|parsing the body|损坏", re.I)),
    ("server_error", re.compile(r"服务器内部错误|内部异常|故障注入|10051|500", re.I)),
    ("extra_field", re.compile(r"额外字段|未知字段|多余字段|unexpected|extra.?field", re.I)),
    ("default_positive", re.compile(r"合法|正常|正向|成功", re.I)),
]


def _dedup_shape(value: Any) -> Any:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        if value == 0:
            return "zero"
        return "neg_int" if value < 0 else "int"
    if isinstance(value, float):
        if value == 0:
            return "zero"
        return "neg_float" if value < 0 else "float"
    if isinstance(value, str):
        if value == "":
            return "empty_str"
        if not value.strip():
            return "blank_str"
        trimmed = value.strip()
        if trimmed.startswith("${") and trimmed.endswith("}") and trimmed.count("${") == 1:
            return f"var:{trimmed}"
        if len(value) > 100:
            return "long_str"
        return "str"
    if isinstance(value, list):
        if not value:
            return "empty_list"
        return ["list", _dedup_shape(value[0])]
    if isinstance(value, dict):
        return {str(k): _dedup_shape(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    return type(value).__name__


def _headers_shape(headers: Any) -> dict[str, str]:
    if not isinstance(headers, dict):
        return {}
    result: dict[str, str] = {}
    for k, v in sorted(headers.items(), key=lambda kv: str(kv[0]).lower()):
        lk = str(k).lower().strip()
        val = "" if v is None else str(v).strip()
        if lk == "content-type":
            result[lk] = val.split(";", 1)[0].strip().lower()
        else:
            result[lk] = "empty" if not val else "nonempty"
    return result


def _assertions_code_signature(assertions: Any) -> tuple[tuple[str, str, str], ...]:
    if not isinstance(assertions, list):
        return ()
    sig: list[tuple[str, str, str]] = []
    for item in assertions:
        if not isinstance(item, dict) or item.get("type") != "jsonpath":
            continue
        path = str(item.get("target") or item.get("path") or "").strip()
        if path in {"$.code", "$.errCode", "$.errorCode", "$.data.errors"}:
            sig.append((path, str(item.get("operator") or ""), str(item.get("expected", ""))))
    return tuple(sorted(set(sig)))


def _scenario_intent_tags(name: str, body: Any) -> set[str]:
    text = str(name or "")
    tags = {tag for tag, pattern in _INTENT_PATTERNS if pattern.search(text)}
    if isinstance(body, dict):
        for key, val in body.items():
            if isinstance(val, str):
                lower_val = val.lower()
                if "nonexist" in lower_val or "not_exist" in lower_val:
                    tags.add("nonexistent")
                if "wrong" in lower_val and "pass" in key.lower():
                    tags.add("wrong_password")
                if "disabled" in lower_val:
                    tags.add("disabled")
                if "locked" in lower_val:
                    tags.add("locked")
    return tags


def _normalize_case_name(name: str) -> str:
    cleaned = re.sub(r"[\s\-—–·•:：,，。；;()（）\[\]【】\"'`]+", "", str(name or "").lower())
    return cleaned


def _name_overlap_ratio(a: str, b: str) -> float:
    na, nb = _normalize_case_name(a), _normalize_case_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return min(len(na), len(nb)) / max(len(na), len(nb))
    set_a, set_b = set(na), set(nb)
    return len(set_a & set_b) / max(len(set_a | set_b), 1)


def _case_dedup_profile(case: dict[str, Any]) -> dict[str, Any]:
    body = case.get("body")
    headers = case.get("headers") if isinstance(case.get("headers"), dict) else {}
    query = case.get("query") if isinstance(case.get("query"), dict) else {}
    path_values = case.get("pathValues") if isinstance(case.get("pathValues"), dict) else {}
    assertions = case.get("assertions") if isinstance(case.get("assertions"), list) else []
    return {
        "route": (
            str(case.get("method") or "").upper(),
            str(case.get("path") or ""),
            str(case.get("category") or ""),
            int(case.get("expectedStatus") or 0),
            case.get("authOverride") or "",
        ),
        "headersShape": json.dumps(_headers_shape(headers), sort_keys=True, ensure_ascii=False),
        "queryShape": json.dumps(_dedup_shape(query), sort_keys=True, ensure_ascii=False),
        "pathShape": json.dumps(_dedup_shape(path_values), sort_keys=True, ensure_ascii=False),
        "bodyShape": json.dumps(_dedup_shape(body), sort_keys=True, ensure_ascii=False),
        "codeSig": _assertions_code_signature(assertions),
        "tags": _scenario_intent_tags(str(case.get("name") or ""), body),
        "name": str(case.get("name") or ""),
        "normName": _normalize_case_name(str(case.get("name") or "")),
    }


def _is_duplicate_case(candidate: dict[str, Any], existing: dict[str, Any]) -> bool:
    # Same endpoint + HTTP status + explicit business code (e.g. 401 code=10011 in 权限校验 vs 异常处理)
    # should not be duplicated across categories when request inputs are identical.
    if (
        candidate["route"][0] == existing["route"][0]
        and candidate["route"][1] == existing["route"][1]
        and candidate["route"][3] == existing["route"][3]
        and candidate["route"][2] != existing["route"][2]
        and candidate["codeSig"]
        and candidate["codeSig"] == existing["codeSig"]
        and candidate["headersShape"] == existing["headersShape"]
        and candidate["queryShape"] == existing["queryShape"]
        and candidate["pathShape"] == existing["pathShape"]
        and candidate["bodyShape"] == existing["bodyShape"]
    ):
        return True
    if candidate["route"] != existing["route"]:
        return False
    if (
        candidate["headersShape"] != existing["headersShape"]
        or candidate["queryShape"] != existing["queryShape"]
        or candidate["pathShape"] != existing["pathShape"]
        or candidate["bodyShape"] != existing["bodyShape"]
    ):
        return False
    # If both specify explicit business code assertions and they differ (e.g. 20004 vs 20005), keep both.
    if candidate["codeSig"] and existing["codeSig"] and candidate["codeSig"] != existing["codeSig"]:
        return False
    if candidate["normName"] and candidate["normName"] == existing["normName"]:
        return True

    category = candidate["route"][2]
    specific_tags_c = candidate["tags"] - {"default_positive"}
    specific_tags_e = existing["tags"] - {"default_positive"}
    if specific_tags_c and specific_tags_e and specific_tags_c != specific_tags_e:
        return False

    if category in {"参数校验", "权限校验"}:
        return True
    if category == "异常处理":
        if specific_tags_c and specific_tags_c == specific_tags_e:
            return True
        if specific_tags_c == specific_tags_e and candidate["codeSig"] and candidate["codeSig"] == existing["codeSig"]:
            return True
        if not specific_tags_c and not specific_tags_e:
            return _name_overlap_ratio(candidate["name"], existing["name"]) >= 0.55
        return False
    if category == "正向场景":
        if specific_tags_c or specific_tags_e:
            return specific_tags_c == specific_tags_e and _name_overlap_ratio(candidate["name"], existing["name"]) >= 0.5
        if "default_positive" in candidate["tags"] and "default_positive" in existing["tags"]:
            return True
        return _name_overlap_ratio(candidate["name"], existing["name"]) >= 0.65
    return False


def deduplicate_generated_cases(
    generated: list[dict[str, Any]],
    existing_cases: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Filter out cases that duplicate existing DB cases or earlier cases in the same batch."""
    seen_profiles = [_case_dedup_profile(item) for item in (existing_cases or [])]
    kept: list[dict[str, Any]] = []
    skipped = 0
    for item in generated:
        profile = _case_dedup_profile(item)
        if any(_is_duplicate_case(profile, existing) for existing in seen_profiles):
            skipped += 1
            continue
        seen_profiles.append(profile)
        kept.append(item)
    return kept, skipped


def _compact_existing_cases(existing_cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    compact: list[dict[str, Any]] = []
    for item in existing_cases[:80]:
        entry: dict[str, Any] = {
            "endpointId": item.get("endpointId") or "",
            "category": item.get("category") or "",
            "name": item.get("name") or "",
            "expectedStatus": item.get("expectedStatus"),
        }
        if item.get("headers"):
            entry["headers"] = item["headers"]
        if item.get("query"):
            entry["query"] = item["query"]
        if item.get("body") is not None:
            entry["body"] = item["body"]
        if item.get("assertions"):
            entry["assertions"] = item["assertions"]
        compact.append(entry)
    return compact


def _safe_case_assertions(raw_assertions: Any, expected_business_code: Any = None) -> list[dict[str, Any]]:
    validated: list[dict[str, Any]] = []
    if isinstance(raw_assertions, list):
        for entry in raw_assertions[:20]:
            try:
                validated.extend(validate_assertions_payload([entry]))
            except ValueError:
                continue
    if expected_business_code is not None and not isinstance(expected_business_code, bool):
        has_code_assertion = any(
            item.get("type") == "jsonpath" and (item.get("target") or item.get("path")) in {"$.code", "$.errCode", "$.errorCode"}
            for item in validated
        )
        if not has_code_assertion:
            code_val: Any = expected_business_code
            if isinstance(code_val, str) and re.fullmatch(r"-?\d+", code_val.strip()):
                code_val = int(code_val.strip())
            validated.insert(0, {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": code_val})
    return validated


def _enforce_spec_rules_on_case(
    case: dict[str, Any],
    endpoint: dict[str, Any],
    spec_rules: dict[str, Any],
    *,
    apply_custom_name_prefix: bool = False,
) -> dict[str, Any]:
    """Deterministically enforce required project spec rules on a generated case."""
    rules_list = spec_rules.get("rules") or []
    required_blob = "\n".join(f"{r[0]} {r[1]}" for r in rules_list if isinstance(r, list) and len(r) >= 3 and r[2] == "必选")

    assertions = list(case.get("assertions") or [])
    # 1. Auto-correct root JSONPath assertions (e.g. $.city -> $.data.city) when response wraps fields under $.data.*
    if "$.data." in required_blob or "响应包裹" in required_blob:
        resp_fields = extract_response_fields(endpoint)
        json_paths = {f["jsonPath"] for f in resp_fields}
        if json_paths:
            fixed_assertions = []
            for a in assertions:
                if isinstance(a, dict) and a.get("type") == "jsonpath":
                    target = str(a.get("path") or a.get("target") or "").strip()
                    if target.startswith("$.") and not target.startswith("$.data.") and target not in json_paths:
                        candidate = "$.data." + target[2:]
                        if candidate in json_paths:
                            a = {**a, "target": candidate}
                            a.pop("path", None)
                fixed_assertions.append(a)
            assertions = fixed_assertions

    # 2. Ensure required $.code assertion when the endpoint documents a unique business code for expectedStatus
    if ("业务码" in required_blob or "$.code" in required_blob) and not any(
        isinstance(a, dict) and a.get("type") == "jsonpath" and (a.get("target") or a.get("path")) in {"$.code", "$.errCode", "$.errorCode"}
        for a in assertions
    ):
        codes = response_business_codes(
            endpoint.get("responses") or {},
            int(case.get("expectedStatus") or 200),
            positive=case.get("category") == "正向场景",
        )
        if len(codes) == 1:
            assertions.insert(0, {"type": "jsonpath", "target": "$.code", "operator": "eq", "expected": codes[0]})

    case["assertions"] = assertions

    # 3. For rule-based generation on projects with saved custom naming rules ("[模块] ..."), add [模块] prefix
    if apply_custom_name_prefix and spec_rules.get("isCustom"):
        naming_fmt = ""
        for sec in spec_rules.get("sections") or []:
            for field in (sec.get("fields") or []) if isinstance(sec, dict) else []:
                if isinstance(field, list) and len(field) >= 2 and "命名格式" in str(field[0]):
                    naming_fmt = str(field[1]).strip()
        if naming_fmt.startswith("[") and not re.match(r"^\[.+?\]", str(case.get("name") or "")):
            tag = (endpoint.get("tags") or ["接口"])[0]
            case["name"] = f"[{tag}] {case['name']}"[:160]

    return case


def generate_with_llm(endpoints: list[dict[str, Any]], categories: list[str], config: AiConnection, *,
                      prompt: str, user_context: dict[str, Any],
                      existing_cases: list[dict[str, Any]] | None = None,
                      project_memories: list[str] | None = None,
                      spec_rules: list[str] | None = None) -> list[dict[str, Any]]:
    invalid_message = "模型未返回有效用例列表，请检查模型输出格式或选择 Schema 规则生成"
    endpoint_payloads = []
    for item in endpoints:
        payload = {key: value for key, value in item.items()
                   if key in {"id", "method", "path", "summary", "description", "deprecated", "security", "params", "body", "responses"}}
        error_scenarios = documented_error_scenarios(item)
        if error_scenarios:
            payload["documentedErrorScenarios"] = error_scenarios
        endpoint_payloads.append(payload)

    instruction: dict[str, Any] = {
        "stage": "generateCases",
        "instructions": prompt,
        "allowedCategories": categories,
        "outputSchema": {
            "items": [{
                "endpointId": "原样使用输入中的 id",
                "name": "用例名称",
                "category": "允许类型之一",
                "pathValues": {},
                "headers": {},
                "query": {},
                "body": None,
                "expectedStatus": 200,
                "expectedBusinessCode": None,
                "authOverride": None,
                "assertions": [],
                "enabled": True,
            }]
        },
        "endpoints": endpoint_payloads,
        "userContext": user_context,
    }
    if existing_cases:
        instruction["existingCases"] = _compact_existing_cases(existing_cases)
    if project_memories:
        instruction["projectMemories"] = [str(m)[:500] for m in project_memories[:20] if str(m).strip()]
    if spec_rules:
        instruction["projectSpecRules"] = [str(r)[:400] for r in spec_rules[:30] if str(r).strip()]

    result = generation_response(config, instruction, invalid_message)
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
        if schema and category in {"正向场景", "权限校验"} and not isinstance(body, str):
            body = sample_value(schema, body if body is not None else NO_SAMPLE)
        query = item.get("query") if isinstance(item.get("query"), dict) else {}
        headers = item.get("headers") if isinstance(item.get("headers"), dict) else {}
        raw_path_values = item.get("pathValues") if isinstance(item.get("pathValues"), dict) else {}
        path_values = {str(k): "" if v is None else str(v) for k, v in raw_path_values.items() if str(k).strip()}
        case_name = str(item.get("name") or f"{endpoint['summary']} - {category}")[:160]

        # Deterministic guard: if a negative case targets a path param (e.g. non-integer ID or 404 not found)
        # and the LLM omitted pathValues, synthesize an appropriate invalid/nonexistent path value instead of "1".
        ep_path_params = [p for p in (endpoint.get("params") or []) if isinstance(p, dict) and p.get("in") == "path" and p.get("name")]
        if ep_path_params and not path_values:
            if expected in {400, 422} and re.search(r"非整数|非数字|类型错误|格式错误|非法.*id|invalid.*id", case_name, re.I):
                for pp in ep_path_params:
                    pschema = pp.get("schema") or pp
                    if isinstance(pschema, dict) and pschema.get("type") in {"integer", "number"}:
                        path_values[pp["name"]] = "abc"
                        break
            elif expected == 404 and re.search(r"不存在|未找到|not.?found", case_name, re.I):
                for pp in ep_path_params:
                    pschema = pp.get("schema") or pp
                    path_values[pp["name"]] = (
                        "999999999" if isinstance(pschema, dict) and pschema.get("type") in {"integer", "number"} else "nonexistent-id-404"
                    )

        assertions = _safe_case_assertions(item.get("assertions"), item.get("expectedBusinessCode"))
        enabled = bool(item.get("enabled", expected < 500))
        explicit_auth = item.get("authOverride")
        if explicit_auth == "none":
            auth_override = "none"
        elif category == "权限校验" and endpoint.get("security") and not headers.get("Authorization") and not headers.get("authorization"):
            # Only strip Authorization automatically for missing-auth / unauthenticated cases,
            # NOT for expired/invalid-token/disabled-user/forbidden-role cases.
            is_missing_auth_case = bool(re.search(r"缺少|未认证|未登录|无令牌|无凭证|missing|without|unauth|10011", case_name, re.I))
            is_other_auth_case = bool(re.search(r"过期|无效|禁用|锁定|角色|无权限|越权|expired|invalid|disabled|locked|forbidden|10012|10013|10021|20004|20005", case_name, re.I))
            auth_override = "none" if (is_missing_auth_case or not is_other_auth_case) else None
        else:
            auth_override = None
        generated.append(case_for(
            endpoint,
            case_name,
            category,
            expected,
            body=body,
            query={str(k): "" if v is None else str(v) for k, v in query.items()},
            path_values=path_values or None,
            headers={str(k): "" if v is None else str(v) for k, v in headers.items()},
            auth_override=auth_override,
            assertions=assertions,
            enabled=enabled,
        ))
    if not generated:
        if existing_cases:
            return []
        raise ValueError("模型未返回可用用例，请检查模型输出格式或选择 Schema 规则生成")
    return generated


def _execute_case_generation(
    body: GenerateRequest,
    pid: str,
    on_progress: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    def emit(percent: int, stage: str, message: str) -> None:
        if on_progress:
            on_progress(percent, stage, message)

    emit(8, "validate", "正在校验生成选项与模型配置…")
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
    if body.supervisorGuard and extra_conditions:
        from ..services.guardrails import validate_supervisor_input
        from ..services.supervisor_graph import _check_ambiguity, _check_danger
        check = validate_supervisor_input(extra_conditions)
        if not check["ok"]:
            raise HTTPException(400, f"Supervisor 前置护栏拦截（{check['code']}）：{check['reason']}")
        risks = _check_danger(extra_conditions)
        if risks:
            raise HTTPException(400, f"Supervisor 安全护栏拦截：{'；'.join(risks)}。请确认目标范围或去除高风险指令后再生成。")
        if auto_select and not attachment and _check_ambiguity(extra_conditions):
            raise HTTPException(400, "Supervisor 路由提示：补充条件过于模糊，未自动匹配接口。请明确接口名称、模块或业务场景（例如：为登录接口生成密码错误和账号锁定用例）。")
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
            endpoint_ids = select_generation_endpoints(
                llm_config, prompt, user_context, project_id=pid, on_progress=on_progress
            )
    except ValueError as error:
        raise HTTPException(502, str(error)) from error
    overrides = {} if auto_select else body.endpointOverrides
    emit(48, "load_endpoints", f"正在读取 {len(endpoint_ids)} 个接口的完整定义与 Schema…")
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
        existing_cases: list[dict[str, Any]] = []
        if auto_select or not body.replaceExisting:
            existing_rows = connection.execute(
                f"SELECT * FROM cases WHERE project_id=? AND endpoint_id IN ({','.join('?' for _ in selected)})",
                [pid, *selected],
            ).fetchall()
            existing_cases = [case_wire(row) for row in existing_rows]
        spec_rules = load_project_spec_rules(connection, pid)

    preview_names = "、".join(f"{ep['method']} {ep['path']}" for ep in selected_endpoints[:3])
    if len(selected_endpoints) > 3:
        preview_names += f" 等 {len(selected_endpoints)} 个接口"
    emit(56, "endpoints_ready", f"已锁定目标接口：{preview_names}")

    project_memories = [m["text"] for m in load_project_memories(rt, pid)] if llm_config else []
    prompt_spec_rules = format_spec_rules_for_prompt(spec_rules) if llm_config else []
    if llm_config:
        emit(
            59,
            "load_memories",
            f"已加载 {len(spec_rules['rules'])} 条项目测试规范"
            + (f"与 {len(project_memories)} 条项目记忆" if project_memories else "")
            + "，将按规范约束生成用例…",
        )

    try:
        if llm_config:
            existing_hint = f"（已存在 {len(existing_cases)} 条用例，将自动去重）" if existing_cases else ""
            emit(62, "generate_cases", f"正在调用 AI 生成用例（场景：{' / '.join(categories)}）{existing_hint}…")
            generated = generate_with_llm(selected_endpoints, categories, llm_config,
                                          prompt=prompt, user_context=user_context,
                                          existing_cases=existing_cases,
                                          project_memories=project_memories,
                                          spec_rules=prompt_spec_rules)
        else:
            emit(65, "generate_cases", f"正在按接口 Schema 与 {len(spec_rules['rules'])} 条测试规范生成用例…")
            generated = [case for endpoint in selected_endpoints for case in build_cases(endpoint, categories)]
    except ValueError as error:
        raise HTTPException(502, str(error)) from error

    emit(84, "expand_datasets", f"已生成 {len(generated)} 条候选用例，正在按测试规范校验与去重…")
    endpoint_by_id = {endpoint["id"]: endpoint for endpoint in selected_endpoints}
    for item in generated:
        ep = endpoint_by_id.get(item["endpointId"])
        if ep:
            _enforce_spec_rules_on_case(item, ep, spec_rules, apply_custom_name_prefix=not llm_config)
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

    generated, skipped_duplicates = deduplicate_generated_cases(
        generated,
        existing_cases if (auto_select or not body.replaceExisting) else [],
    )
    if llm_config and "异常处理" in categories:
        baseline = [*(existing_cases if (auto_select or not body.replaceExisting) else []), *generated]
        supplement_categories = [c for c in categories if c in {"参数校验", "异常处理"}]
        supplement_candidates = []
        for endpoint in selected_endpoints:
            if not any(item.get("code") is not None for item in documented_error_scenarios(endpoint)):
                continue
            for rule_case in build_cases(endpoint, supplement_categories):
                if rule_case["category"] == "异常处理" and any((a.get("target") or a.get("path")) == "$.code" for a in (rule_case.get("assertions") or [])):
                    supplement_candidates.append(rule_case)
        supplemented, _ = deduplicate_generated_cases(supplement_candidates, baseline)
        if supplemented:
            generated.extend(supplemented)
            emit(87, "supplement", f"已按接口文档错误码定义自动补齐 {len(supplemented)} 条未覆盖的失败用例…")
    if skipped_duplicates > 0:
        emit(89, "dedup", f"已自动过滤 {skipped_duplicates} 条重复用例，保留 {len(generated)} 条新增用例…")
    emit(92, "saving", f"正在保存 {len(generated)} 条测试用例到用例库…")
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
            connection.execute("""INSERT INTO cases(id,project_id,name,category,endpoint_id,method,path,query_json,path_values_json,headers_json,body_json,expected_status,enabled,auth_override,updated_at,request_definition_json,assertions_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["id"], pid, item["name"], item["category"], item["endpointId"], item["method"], item["path"],
                 json.dumps(item["query"], ensure_ascii=False), json.dumps(item["pathValues"], ensure_ascii=False), json.dumps(item["headers"], ensure_ascii=False),
                 json.dumps(item["body"], ensure_ascii=False) if item["body"] is not None else None,
                 item["expectedStatus"], 1 if item.get("enabled", True) else 0, item["authOverride"], rt.now(),
                 json.dumps(custom_definition, ensure_ascii=False) if custom_definition else None,
                 json.dumps(item.get("assertions") or [], ensure_ascii=False)))
    result: dict[str, Any] = {"count": len(generated), "mode": "ai" if llm_config else "rules"}
    if auto_select:
        result["endpointCount"] = len({item["endpointId"] for item in generated})
    if skipped_duplicates > 0:
        result["skippedDuplicates"] = skipped_duplicates
    return result


@router.post("/api/cases/generate")
def generate_cases(body: GenerateRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    return _execute_case_generation(body, auth.project_id)


@router.post("/api/cases/generate/stream")
def generate_cases_stream(body: GenerateRequest, auth: AuthContext = require_project("qa", token_scope="write")):
    pid = auth.project_id
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def on_progress(percent: int, stage: str, message: str) -> None:
        events.put({"type": "progress", "percent": percent, "stage": stage, "message": message})

    def worker() -> None:
        try:
            result = _execute_case_generation(body, pid, on_progress=on_progress)
            skipped = int(result.get("skippedDuplicates") or 0)
            if result["count"] == 0 and skipped > 0:
                done_msg = f"已完成，本次 {skipped} 条候选用例均已存在，未重复写入"
            elif skipped > 0:
                done_msg = f"已完成，共写入 {result['count']} 条新用例（已自动跳过 {skipped} 条重复用例）"
            else:
                done_msg = f"已完成，共写入 {result['count']} 条用例"
            events.put({"type": "done", "percent": 100, "result": result, "message": done_msg})
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
            events.put({"type": "error", "status": exc.status_code, "detail": detail})
        except Exception as exc:
            events.put({"type": "error", "status": 500, "detail": f"生成失败：{exc}"})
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

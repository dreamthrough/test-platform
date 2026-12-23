"""Server-side persisted project test specifications and per-user Agent conversation history."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..runtime import rt
from ..security import AuthContext, require_project

router = APIRouter()

DEFAULT_SPEC_RULES = {
    "rules": [
        ["HTTP 状态码断言", "按接口定义的预期状态码校验，失败直接判定用例失败", "必选"],
        ["响应体 schema 校验", "必填字段存在、类型一致、枚举值在范围内", "必选"],
        ["业务码断言", "code = 0，message 非空", "必选"],
        ["响应时间断言", "业务接口 P95 不超过 800ms", "建议"],
        ["幂等性校验", "重复提交同一请求，结果一致且不产生重复数据", "建议"],
    ],
    "sections": [
        {
            "title": "用例命名规范",
            "fields": [
                ["命名格式", "[服务] 动作_场景_预期"],
                ["示例", "[订单] 创建订单_缺必填字段_返回 400"],
                ["用例分层", "冒烟（P0）/ 核心（P1）/ 边界与异常（P2）"],
                ["默认启用", "P0、P1 默认启用；P2 需执行计划显式勾选"],
            ],
        },
        {
            "title": "数据与环境规范",
            "fields": [
                ["数据隔离", "用例数据必须带 autotest_ 前缀，执行后由夹具清理"],
                ["禁止直连", "只能调用对外接口，不直连被测服务的数据库"],
                ["环境标签", "仅可在「测试环境 / 预发环境」执行，生产环境只读巡检"],
                ["敏感字段", "手机号、身份证、银行卡在记录中脱敏存储"],
            ],
        },
    ],
}


class SpecRulesPayload(BaseModel):
    rules: list[list[str]] = Field(default_factory=list, max_length=100)
    sections: list[dict[str, Any]] = Field(default_factory=list, max_length=20)


class ConversationPayload(BaseModel):
    turns: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


@router.get("/api/spec-rules")
def get_spec_rules(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT rules_json, sections_json, updated_at FROM project_spec_rules WHERE project_id=?",
            (auth.project_id,),
        ).fetchone()
    if not row:
        return {**DEFAULT_SPEC_RULES, "updatedAt": None}
    return {
        "rules": json.loads(row["rules_json"]),
        "sections": json.loads(row["sections_json"]),
        "updatedAt": row["updated_at"],
    }


@router.put("/api/spec-rules")
def save_spec_rules(body: SpecRulesPayload, auth: AuthContext = require_project("qa", token_scope="write")):
    for rule in body.rules:
        if len(rule) != 3 or any(not str(item).strip() for item in rule):
            raise HTTPException(400, "每条规范需包含名称、说明和级别")
    ts = rt.now()
    rules_json = json.dumps(body.rules, ensure_ascii=False)
    sections_json = json.dumps(body.sections, ensure_ascii=False)
    with rt.db() as connection:
        connection.execute(
            """INSERT INTO project_spec_rules(project_id, rules_json, sections_json, updated_by, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT (project_id) DO UPDATE SET
                rules_json=excluded.rules_json,
                sections_json=excluded.sections_json,
                updated_by=excluded.updated_by,
                updated_at=excluded.updated_at""",
            (auth.project_id, rules_json, sections_json, auth.user_id, ts),
        )
    return {"rules": body.rules, "sections": body.sections, "updatedAt": ts}


@router.get("/api/agent/conversation")
def get_agent_conversation(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        row = connection.execute(
            "SELECT turns_json, updated_at FROM agent_conversations WHERE project_id=? AND user_id=?",
            (auth.project_id, auth.user_id),
        ).fetchone()
    if not row:
        return {"turns": [], "updatedAt": None}
    try:
        turns = json.loads(row["turns_json"] or "[]")
    except (TypeError, ValueError):
        turns = []
    return {"turns": turns if isinstance(turns, list) else [], "updatedAt": row["updated_at"]}


@router.put("/api/agent/conversation")
def save_agent_conversation(body: ConversationPayload, auth: AuthContext = require_project("dev", token_scope="run")):
    # Cap stored history to latest 50 turns and 512 KB serialized payload.
    turns = body.turns[-50:]
    encoded = json.dumps(turns, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > 512 * 1024:
        raise HTTPException(400, "对话记录体积超出限制")
    ts = rt.now()
    with rt.db() as connection:
        connection.execute(
            """INSERT INTO agent_conversations(project_id, user_id, turns_json, updated_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT (project_id, user_id) DO UPDATE SET
                turns_json=excluded.turns_json,
                updated_at=excluded.updated_at""",
            (auth.project_id, auth.user_id, encoded, ts),
        )
    return {"count": len(turns), "updatedAt": ts}


@router.delete("/api/agent/conversation")
def clear_agent_conversation(auth: AuthContext = require_project("dev", token_scope="run")):
    with rt.db() as connection:
        connection.execute(
            "DELETE FROM agent_conversations WHERE project_id=? AND user_id=?",
            (auth.project_id, auth.user_id),
        )
    return {"ok": True}

"""Server-side persisted project test specifications and per-user Agent conversation history."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..project_memory import load_project_memories
from ..runtime import rt
from ..security import AuthContext, require_project

router = APIRouter()

DEFAULT_SPEC_RULES = {
    "rules": [
        ["HTTP 状态码断言", "按接口定义的预期状态码校验，失败直接判定用例失败", "必选"],
        ["响应包裹路径规范", "业务字段位于 $.data.* 下（统一外层 {code, message, data, traceId}），编写 JSONPath 断言必须使用 $.data.<字段名>（如 $.data.city），避免误写根路径", "必选"],
        ["业务码断言", "正向场景校验 $.code == 0（或文档声明成功码），失败场景按文档校验对应错误业务码（如 10001/10002/20003/20004/20005/10051）", "必选"],
        ["失败用例错误码全覆盖", "失败/异常用例必须完整覆盖接口文档 responses 中声明的所有 400/401/403/500 状态码与触发条件（含非法 JSON 语法、损坏 multipart 与故障注入契约）", "必选"],
        ["用例生成去重规范", "追加生成或 AI 自动匹配前先核对目标接口已有用例，禁止仅更换测试值或措辞重复创建相同校验条件", "必选"],
        ["响应体 schema 校验", "必填字段存在、类型一致、枚举值与边界在范围内", "必选"],
        ["响应时间断言", "业务接口 P95 不超过 800ms", "建议"],
        ["幂等性校验", "重复提交同一请求，结果一致且不产生重复数据", "建议"],
    ],
    "sections": [
        {
            "title": "用例命名规范",
            "fields": [
                ["命名格式", "[模块] 动作_场景_预期"],
                ["示例", "[认证] 用户登录_账号为空字符串_返回 400 (code=10001)"],
                ["用例分层", "冒烟（P0）/ 核心（P1）/ 边界与异常（P2）"],
                ["默认启用", "P0、P1 默认启用；5xx 故障注入契约用例默认关闭按需启用"],
            ],
        },
        {
            "title": "数据与环境规范",
            "fields": [
                ["特殊账号占位", "账号禁用（403/20005）使用 ${disabled_account}、账号锁定（403/20004）使用 ${locked_account}，禁止写入真实账号凭据"],
                ["多文档消歧", "同时存在内置演示文档与真实导入文档重名路径时，优先采用真实导入文档定义"],
                ["数据隔离", "用例数据使用虚构测试值或 autotest_ 前缀，避免污染真实数据"],
                ["敏感字段", "密码、Token、手机号、身份证等在报告与记忆中脱敏或通过环境变量注入"],
            ],
        },
    ],
}


def load_project_spec_rules(connection, project_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT rules_json, sections_json, updated_at FROM project_spec_rules WHERE project_id=?",
        (project_id,),
    ).fetchone()
    if not row:
        return {
            "rules": [list(r) for r in DEFAULT_SPEC_RULES["rules"]],
            "sections": [
                {"title": s["title"], "fields": [list(f) for f in s["fields"]]}
                for s in DEFAULT_SPEC_RULES["sections"]
            ],
            "updatedAt": None,
            "isCustom": False,
        }
    return {
        "rules": json.loads(row["rules_json"]),
        "sections": json.loads(row["sections_json"]),
        "updatedAt": row["updated_at"],
        "isCustom": True,
    }


def format_spec_rules_for_prompt(spec_rules: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for rule in spec_rules.get("rules") or []:
        if isinstance(rule, list) and len(rule) >= 3:
            lines.append(f"[{rule[2]}] {rule[0]}：{rule[1]}")
    for section in spec_rules.get("sections") or []:
        if not isinstance(section, dict):
            continue
        sec_title = str(section.get("title") or "").strip()
        for field in section.get("fields") or []:
            if isinstance(field, list) and len(field) >= 2:
                lines.append(f"[{sec_title}] {field[0]}：{field[1]}")
    return lines


def _memory_to_rule(text: str) -> list[str]:
    cleaned = (text or "").strip()
    if "：" in cleaned[:24]:
        title, desc = cleaned.split("：", 1)
    elif ":" in cleaned[:24]:
        title, desc = cleaned.split(":", 1)
    else:
        title, desc = "项目沉淀规范", cleaned
    return [title.strip()[:30] or "项目沉淀规范", desc.strip()[:300] or cleaned[:300], "必选"]


class SpecRulesPayload(BaseModel):
    rules: list[list[str]] = Field(default_factory=list, max_length=100)
    sections: list[dict[str, Any]] = Field(default_factory=list, max_length=20)


class ConversationPayload(BaseModel):
    turns: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


@router.get("/api/spec-rules")
def get_spec_rules(auth: AuthContext = require_project("viewer", token_scope="read")):
    with rt.db() as connection:
        data = load_project_spec_rules(connection, auth.project_id)
    return {"rules": data["rules"], "sections": data["sections"], "updatedAt": data["updatedAt"]}


@router.post("/api/spec-rules/sync-memories")
def sync_memories_to_spec_rules(auth: AuthContext = require_project("qa", token_scope="write")):
    """Sync project agent memories into project_spec_rules with automatic deduplication."""
    pid = auth.project_id
    memories = load_project_memories(rt, pid)
    with rt.db() as connection:
        current = load_project_spec_rules(connection, pid)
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
            title_norm = rule[0].lower()
            desc_prefix = rule[1][:24].lower()
            if any(r[0].lower() == title_norm or (desc_prefix and desc_prefix in r[1].lower()) for r in rules):
                continue
            if desc_prefix and desc_prefix in existing_blob:
                continue
            rules.append(rule)
            existing_blob += "\n" + rule[0].lower() + " " + rule[1].lower()
            added += 1
        ts = rt.now()
        connection.execute(
            """INSERT INTO project_spec_rules(project_id, rules_json, sections_json, updated_by, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT (project_id) DO UPDATE SET
                rules_json=excluded.rules_json,
                sections_json=excluded.sections_json,
                updated_by=excluded.updated_by,
                updated_at=excluded.updated_at""",
            (pid, json.dumps(rules, ensure_ascii=False), json.dumps(sections, ensure_ascii=False), auth.user_id, ts),
        )
    return {"rules": rules, "sections": sections, "updatedAt": ts, "addedCount": added, "memoryCount": len(memories)}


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

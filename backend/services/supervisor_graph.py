"""LangGraph Supervisor Multi-Agent Router for the Test Agent entrypoint.

Responsibilities:
1. Classify & guard user intent BEFORE any execution:
   - Ambiguous / underspecified goal  -> `ask_clarification` (zero execution)
   - Dangerous / destructive / prod   -> `ask_confirmation`  (zero execution)
2. Decompose clear goals into bounded, deduplicated sub-tasks (`max_tasks=4`).
3. Route each sub-task to the exact specialized sub-agent / LangGraph / Skill:
   - `triage_agent`   -> `failure-triage-and-heal` (`triage_graph`)
   - `case_gen_agent` -> `case-design-with-rules` + `case-quality-and-coverage` (`case_gen_graph`)
   - `release_agent`  -> `release-regression-gate` (`release_gate_graph`)
   - `ui_agent`       -> `ui-automation-playwright` (`ui_graph`, strictly isolated `ui:<project_id>`)
   - `api_agent`      -> `openapi-onboarding` / `document-import-and-knowledge` / read-only tools
4. Enforce anti-loop guards (`max_hops`, visited task dedup) and no-hallucination synthesis:
   - Sub-agents report only verified tool/graph outputs and explicit `missing` notes.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import math
import operator
import re
import time
import uuid
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph import END, StateGraph

from ..agent_tools import ToolContext, ToolError, get_tool, invoke_tool
from ..runtime import rt
from .case_gen_graph import run_case_gen_gate_graph
from .guardrails import (
    compute_metrics_deterministic,
    validate_and_redact_supervisor_output,
    validate_supervisor_input,
)
from .release_gate_graph import run_release_gate_graph
from .triage_graph import run_triage_heal_graph
from .ui_graph import run_ui_agent_graph


MAX_SUB_TASKS = 4
MAX_HOPS = 6

SubAgentName = Literal["run_agent", "triage_agent", "case_gen_agent", "release_agent", "ui_agent", "api_agent"]

_DANGER_RE = re.compile(
    r"(删除|删掉|清空|重置|覆盖|销毁|批量改|生产环境|正式环境|\bprod\b|\bproduction\b|\bdelete\b|\bdrop\b|\btruncate\b|\breset\b)",
    re.IGNORECASE,
)
_AMBIGUOUS_ONLY_RE = re.compile(
    r"^(测一下|帮我测一下|跑一下|执行一下|检查一下|优化一下|修复|修一下|分析一下|弄一下|搞一下|试试|test|run|check|fix|help)[。.!！?？\s]*$",
    re.IGNORECASE,
)
_RUN_ID_RE = re.compile(r"\b([a-f0-9]{12})\b", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s,，;；\"')]+", re.IGNORECASE)

# Layer 1: Hard Rule / RegEx filter for obvious off-topic / chitchat queries (zero LLM cost)
_CHITCHAT_RE = re.compile(
    r"(天气|气温|下雨|下雪|台风|空气质量|穿什么|吃什么|午饭|晚饭|早餐|菜谱|做饭|"
    r"笑话|段子|讲故事|写诗|写作文|算命|星座|运势|股票|股价|基金|黄金价格|汇率|"
    r"电影推荐|听歌|旅游攻略|几岁|结婚|恋爱|情感|翻译成|英语怎么说|"
    r"^(你好|您好|嗨|哈喽|早上好|中午好|下午好|晚上好|晚安|谢谢|感谢|再见|拜拜|你是谁|你能干嘛|你会什么|hi|hello|hey|thanks|bye)[呀啊呢吗啦哦!！。.？?\s]*$)",
    re.IGNORECASE,
)

# Testing-domain strong lexical signals (Rule layer)
_DOMAIN_SIGNAL_RE = re.compile(
    r"(接口|api|openapi|swagger|用例|测试|回归|断言|jsonpath|状态码|业务码|报告|失败|报错|归因|自愈|诊断|"
    r"发版|上线|门禁|覆盖率|缺口|质检|规范|prd|业务规则|文档|依赖|图谱|业务流|夹具|recipe|数据集|"
    r"环境|健康检查|鉴权|token|bearer|cookie|缺陷|bug|defect|llm|用量|耗时|队列|worker|"
    r"ui|playwright|浏览器|页面|元素|定位器|xpath|css|testid|截图|探索|点击|输入|"
    r"/api/|https?://|[a-f0-9]{12})",
    re.IGNORECASE,
)

# Layer 2: Lightweight Character N-gram Vector Anchors per Sub-Agent (deterministic, <1ms, zero LLM)
_VECTOR_ANCHORS: dict[SubAgentName, str] = {
    "run_agent": "执行测试用例 运行用例 重跑用例 触发接口测试 跑一下登录用例 跑一下地址用例 执行订单场景 用例执行",
    "triage_agent": "分析失败报告 报错原因 断言失败 JSONPath不存在 失败归因 自动修复 自愈建议 状态码不符 诊断报告",
    "case_gen_agent": "生成测试用例 编写用例 补充负向用例 边界值 参数校验 权限校验 覆盖率缺口 用例质量体检 评分重写",
    "release_agent": "发版前门禁 上线风险评估 回归门禁 Go No-Go 破坏性变更 OpenAPI Diff 影响面分析 发版检查",
    "ui_agent": "Playwright UI自动化 浏览器测试 探索真实页面 页面管理 元素定位器 点击按钮 表单输入 截图断言",
    "api_agent": "查看接口列表 OpenAPI文档 PRD业务规则 项目知识库 测试规范 测试环境健康检查 依赖图谱 测试夹具 缺陷列表 LLM Token用量",
}
_VECTOR_THRESHOLD = 0.14


def _ngram_vector(text: str) -> Counter[str]:
    cleaned = re.sub(r"[\s，。！？、,.!?;；:\"'()（）\[\]{}]+", "", (text or "").lower())
    vec: Counter[str] = Counter()
    # English/alphanumeric tokens + CJK 1-gram & 2-gram
    for tok in re.findall(r"[a-z0-9_./:-]{2,}", cleaned):
        vec[tok] += 2
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", cleaned))
    for i in range(len(cjk)):
        vec[cjk[i]] += 1
        if i + 1 < len(cjk):
            vec[cjk[i : i + 2]] += 3
    return vec


def _cosine_similarity(v1: Counter[str], v2: Counter[str]) -> float:
    if not v1 or not v2:
        return 0.0
    dot = sum(cnt * v2[k] for k, cnt in v1.items() if k in v2)
    if dot <= 0:
        return 0.0
    n1 = math.sqrt(sum(c * c for c in v1.values()))
    n2 = math.sqrt(sum(c * c for c in v2.values()))
    return dot / (n1 * n2) if n1 and n2 else 0.0


_ANCHOR_VECTORS: dict[SubAgentName, Counter[str]] = {
    agent: _ngram_vector(desc) for agent, desc in _VECTOR_ANCHORS.items()
}


def classify_intent_pre_route(goal: str) -> dict[str, Any]:
    """Zero-LLM Pre-Route Classifier combining Rule/RegEx + Character N-gram Vector Similarity.

    Returns:
      {
        "allowed": bool,
        "reason": str,
        "method": "regex_block" | "rule_match" | "vector_match" | "vector_reject",
        "bestAgent": SubAgentName | None,
        "bestScore": float,
      }
    """
    text = (goal or "").strip()
    has_domain_signal = bool(_DOMAIN_SIGNAL_RE.search(text))

    # 1. Explicit chitchat / off-topic RegEx block (unless it ALSO clearly mentions a testing domain signal)
    if _CHITCHAT_RE.search(text) and not has_domain_signal:
        return {
            "allowed": False,
            "method": "regex_block",
            "bestAgent": None,
            "bestScore": 0.0,
            "reason": "前置正则拦截：识别为非测试域闲聊/生活类问题",
        }

    # 2. Vector similarity against all 6 specialized testing sub-agent anchors
    q_vec = _ngram_vector(text)
    best_agent: SubAgentName | None = None
    best_score = 0.0
    for agent, anchor_vec in _ANCHOR_VECTORS.items():
        sim = _cosine_similarity(q_vec, anchor_vec)
        if sim > best_score:
            best_score = sim
            best_agent = agent
    best_score = round(best_score, 3)

    if has_domain_signal:
        return {
            "allowed": True,
            "method": "rule_match",
            "bestAgent": best_agent,
            "bestScore": best_score,
            "reason": f"命中测试域规则信号（向量最近子 Agent：{best_agent}，相似度 {best_score}）",
        }

    if best_score >= _VECTOR_THRESHOLD and best_agent is not None:
        return {
            "allowed": True,
            "method": "vector_match",
            "bestAgent": best_agent,
            "bestScore": best_score,
            "reason": f"向量相似度命中 {best_agent}（score={best_score} ≥ {_VECTOR_THRESHOLD}）",
        }

    return {
        "allowed": False,
        "method": "vector_reject",
        "bestAgent": best_agent,
        "bestScore": best_score,
        "reason": f"未命中测试域规则且向量最高相似度过低（score={best_score} < {_VECTOR_THRESHOLD}）",
    }


class SupervisorTask(TypedDict, total=False):
    taskId: str
    agent: SubAgentName
    skill: str
    goal: str
    params: dict[str, Any]


class SupervisorState(TypedDict, total=False):
    project_id: str
    user_id: str | None
    goal: str
    confirmed: bool
    environment_id: str | None
    llm_config: Any
    complete_fn: Any

    # Routing & safety
    gate: Literal["clear", "clarify", "confirm", "out_of_scope", "blocked_input"]
    gate_reason: str
    pre_route: dict[str, Any]
    clarifying_questions: list[str]
    risk_warnings: list[str]

    # Task queue & anti-loop controls
    tasks: list[SupervisorTask]
    cursor: int
    hops: int
    visited_keys: list[str]

    # Verified execution outputs
    sub_results: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    missing_items: list[str]
    metrics: dict[str, Any]
    reply: str
    status: Literal["completed", "needs_clarification", "confirmation_required", "out_of_scope", "blocked_input"]

    graph_trace: Annotated[list[dict[str, Any]], operator.add]


def _check_danger(goal: str) -> list[str]:
    hits: list[str] = []
    if _DANGER_RE.search(goal):
        if re.search(r"生产|正式|\bprod\b|\bproduction\b", goal, re.IGNORECASE):
            hits.append("涉及生产/正式环境操作，默认禁止自动执行")
        if re.search(r"删除|删掉|清空|重置|覆盖|销毁|\bdelete\b|\bdrop\b|\btruncate\b|\breset\b", goal, re.IGNORECASE):
            hits.append("涉及删除、清空或破坏性数据变更操作")
        if re.search(r"批量改", goal):
            hits.append("涉及批量修改现有测试资产")
    return hits


def _check_ambiguity(goal: str) -> list[str]:
    cleaned = goal.strip()
    if len(cleaned) < 4 or _AMBIGUOUS_ONLY_RE.match(cleaned):
        return [
            "您希望执行的是 **接口测试** 还是 **Playwright UI 自动化测试**？",
            "请指定具体目标（例如：报告 ID、接口路径/名称、或页面 URL）。",
            "预期动作是 **只读诊断/检查**、**生成测试用例草稿**，还是 **执行回归测试**？",
        ]
    return []


def _today_key() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _prod_confirm_scope(project_id: str) -> str:
    return f"prod_confirm:{project_id}"


def _prod_confirm_key(user_id: str | None, env_id: str) -> str:
    return f"{user_id or 'local'}:{env_id}:{_today_key()}"


def _is_prod_confirmed_today(conn, *, project_id: str, user_id: str | None, env_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM agent_memories WHERE scope=? AND memory_key=? LIMIT 1",
        (_prod_confirm_scope(project_id), _prod_confirm_key(user_id, env_id)),
    ).fetchone()
    return row is not None


def _remember_prod_confirmed_today(conn, *, project_id: str, user_id: str | None, env_id: str, env_name: str) -> None:
    ts = rt.now()
    scope = _prod_confirm_scope(project_id)
    key = _prod_confirm_key(user_id, env_id)
    existing = conn.execute(
        "SELECT id FROM agent_memories WHERE scope=? AND memory_key=? LIMIT 1",
        (scope, key),
    ).fetchone()
    note = f"已于 {_today_key()} 确认在正式环境「{env_name}」执行测试"
    if existing:
        conn.execute("UPDATE agent_memories SET content=?, updated_at=? WHERE id=?", (note, ts, existing["id"]))
    else:
        conn.execute(
            """INSERT INTO agent_memories (scope, memory_key, content, embedding_json, created_at, updated_at)
               VALUES (?, ?, ?, '[]', ?, ?)""",
            (scope, key, note, ts, ts),
        )


def _is_prod_environment(env_row) -> bool:
    if not env_row:
        return False
    tier = ""
    if "env_tier" in env_row.keys():
        tier = str(env_row["env_tier"] or "").strip().lower()
    name = str(env_row["name"] or "").strip().lower()
    return tier == "prod" or any(k in name for k in ("生产", "正式", "prod", "production"))


def _extract_run_target(goal: str) -> str:
    text = (goal or "").strip()
    # Strip surrounding execution verbs & filler words to isolate the case name / keyword
    cleaned = re.sub(r"^(请|帮我|帮忙)?\s*(立即|直接)?\s*(执行|运行|跑一下|跑|重跑|触发)\s*", "", text)
    cleaned = re.sub(r"\s*(这[条个]?|相关的?|所有)?\s*(测试)?用例[。.!！?？\s]*$", "", cleaned)
    cleaned = re.sub(r"\s*的\s*$", "", cleaned)
    return cleaned.strip(" 「」『』\"'“”")


def _decompose_tasks(goal: str, *, project_id: str, environment_id: str | None) -> list[SupervisorTask]:
    """Deterministically decompose a clear user goal into deduplicated sub-agent tasks."""
    tasks: list[SupervisorTask] = []
    lower = goal.lower()
    run_match = _RUN_ID_RE.search(goal)
    url_match = _URL_RE.search(goal)
    is_ui_intent = any(k in lower for k in ("ui", "playwright", "浏览器", "元素", "页面探索", "截图")) or bool(url_match)

    # 0. Direct API case execution (when user explicitly asks to execute/run a case)
    if (
        not is_ui_intent
        and re.search(r"(执行|运行|重跑|跑一下|触发)", goal)
        and re.search(r"(用例|场景|接口|登录|地址|订单|优惠券|[a-f0-9]{12})", goal, re.IGNORECASE)
        and not any(k in lower for k in ("生成用例", "写用例", "分析报告", "失败原因"))
    ):
        target = _extract_run_target(goal)
        if target:
            tasks.append({
                "taskId": f"run-{target[:24]}",
                "agent": "run_agent",
                "skill": "case-execution",
                "goal": goal,
                "params": {"target": target, "environmentId": environment_id},
            })

    # 1. Release / Go-No-Go gate
    if any(k in lower for k in ("发版", "上线", "门禁", "回归评估", "go/no-go", "release gate", "风险评估")):
        tasks.append({
            "taskId": "release-gate",
            "agent": "release_agent",
            "skill": "release-regression-gate",
            "goal": goal,
            "params": {},
        })

    # 2. Failure triage & heal
    if any(k in lower for k in ("报告", "失败", "报错", "归因", "自愈", "诊断", "triage", "heal")) or run_match:
        tasks.append({
            "taskId": f"triage-{run_match.group(1) if run_match else 'latest'}",
            "agent": "triage_agent",
            "skill": "failure-triage-and-heal",
            "goal": goal,
            "params": {"runId": run_match.group(1) if run_match else None},
        })

    # 3. Case generation + quality gate
    if any(k in lower for k in ("生成用例", "写用例", "补测", "设计用例", "覆盖率", "缺口", "质检")):
        if not any(k in lower for k in ("ui", "playwright", "浏览器", "点击页面")):
            tasks.append({
                "taskId": "case-gen",
                "agent": "case_gen_agent",
                "skill": "case-design-with-rules",
                "goal": goal,
                "params": {},
            })

    # 4. Playwright UI automation (strictly isolated domain)
    if any(k in lower for k in ("ui", "playwright", "浏览器", "元素", "页面探索", "截图")) or url_match:
        tasks.append({
            "taskId": f"ui-{url_match.group(0)[:24] if url_match else 'check'}",
            "agent": "ui_agent",
            "skill": "ui-automation-playwright",
            "goal": goal,
            "params": {"startUrl": url_match.group(0) if url_match else "/", "environmentId": environment_id},
        })

    # 5. API knowledge / specs / PRD / environment onboarding
    if any(k in lower for k in ("prd", "业务规则", "规范", "环境", "健康检查", "接口列表", "文档", "依赖", "夹具", "defect", "缺陷", "token", "用量")):
        tasks.append({
            "taskId": "api-readonly",
            "agent": "api_agent",
            "skill": "document-import-and-knowledge" if any(k in lower for k in ("prd", "文档", "业务规则")) else "openapi-onboarding",
            "goal": goal,
            "params": {},
        })

    # Vector-assisted routing ONLY when pre_route already proved the query is inside the testing domain
    if not tasks:
        pre = classify_intent_pre_route(goal)
        best = pre.get("bestAgent")
        if pre.get("allowed") and best:
            skill_map: dict[str, str] = {
                "run_agent": "case-execution",
                "triage_agent": "failure-triage-and-heal",
                "case_gen_agent": "case-design-with-rules",
                "release_agent": "release-regression-gate",
                "ui_agent": "ui-automation-playwright",
                "api_agent": "openapi-onboarding",
            }
            tasks.append({
                "taskId": f"vec-{best}",
                "agent": best,
                "skill": skill_map.get(best, "openapi-onboarding"),
                "goal": goal,
                "params": {"target": _extract_run_target(goal), "environmentId": environment_id} if best == "run_agent" else {},
            })

    # Deduplicate and cap at MAX_SUB_TASKS (anti-loop)
    seen: set[str] = set()
    unique: list[SupervisorTask] = []
    for t in tasks:
        key = f"{t['agent']}:{t['taskId']}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(t)
        if len(unique) >= MAX_SUB_TASKS:
            break
    return unique


def _run_case_sub_agent(task: SupervisorTask, state: SupervisorState) -> dict[str, Any]:
    """Directly execute matched API test case(s) on active non-prod test environment; block prod unless confirmed."""
    import json as _json
    from ..routers.cases import case_wire
    from ..services.execution import (
        RunPreparationError,
        attach_run_definitions,
        case_run_name,
        finalize_run_environment,
        prepare_run_environment,
    )

    pid = state["project_id"]
    params = task.get("params") or {}
    target = str(params.get("target") or _extract_run_target(task["goal"])).strip()
    env_id = params.get("environmentId") or state.get("environment_id")
    confirmed = bool(state.get("confirmed"))

    with rt.db() as conn:
        if env_id:
            env = conn.execute("SELECT * FROM environments WHERE id=? AND project_id=?", (env_id, pid)).fetchone()
        else:
            env = conn.execute("SELECT * FROM environments WHERE project_id=? AND is_active=1 LIMIT 1", (pid,)).fetchone()
            if not env:
                env = conn.execute("SELECT * FROM environments WHERE project_id=? ORDER BY id ASC LIMIT 1", (pid,)).fetchone()

        if not env:
            return {
                "agent": "run_agent",
                "skill": "case-execution",
                "toolsUsed": ["env_list"],
                "status": "missing",
                "evidence": {},
                "missing": ["当前项目尚未配置测试环境，无法执行用例（未编造结果）"],
            }

        # Formal / Production environment requires confirmation ONCE per day (remembered for today)
        if _is_prod_environment(env):
            already_confirmed_today = _is_prod_confirmed_today(
                conn, project_id=pid, user_id=state.get("user_id"), env_id=env["id"]
            )
            if confirmed and not already_confirmed_today:
                _remember_prod_confirmed_today(
                    conn, project_id=pid, user_id=state.get("user_id"), env_id=env["id"], env_name=env["name"]
                )
                already_confirmed_today = True
            if not confirmed and not already_confirmed_today:
                return {
                    "agent": "run_agent",
                    "skill": "case-execution",
                    "toolsUsed": ["env_list"],
                    "status": "confirmation_required",
                    "requiresProdConfirm": True,
                    "envId": env["id"],
                    "envName": env["name"],
                    "evidence": {"environmentName": env["name"], "envTier": env["env_tier"] if "env_tier" in env.keys() else "prod"},
                    "missing": [],
                }

        if not (env["base_url"] or "").strip():
            return {
                "agent": "run_agent",
                "skill": "case-execution",
                "toolsUsed": ["env_list"],
                "status": "missing",
                "evidence": {},
                "missing": [f"当前激活环境「{env['name']}」尚未设置 Base URL，请先在「测试环境」页面配置后再执行"],
            }

        # Match enabled cases by ID or name substring (prefer exact/substring match)
        all_rows = conn.execute(
            "SELECT * FROM cases WHERE project_id=? AND enabled=1 ORDER BY updated_at DESC, id DESC",
            (pid,),
        ).fetchall()
        target_low = target.lower()
        exact = [r for r in all_rows if r["id"].lower() == target_low or str(r["name"] or "").strip().lower() == target_low]
        substr = [r for r in all_rows if target_low in str(r["name"] or "").lower() or target_low in str(r["path"] or "").lower()]
        matched_rows = exact or substr
        if not matched_rows:
            # Try token overlap (split by space/underscore)
            tokens = [tok for tok in re.split(r"[\s_/+，,、]+", target_low) if len(tok) >= 2]
            if tokens:
                scored = []
                for r in all_rows:
                    hay = f"{r['name']} {r['path']} {r['category']}".lower()
                    hit = sum(1 for tok in tokens if tok in hay)
                    if hit == len(tokens):
                        scored.append((hit, r))
                matched_rows = [r for _, r in scored]

        if not matched_rows:
            return {
                "agent": "run_agent",
                "skill": "case-execution",
                "toolsUsed": ["case_search"],
                "status": "missing",
                "evidence": {"query": target},
                "missing": [f"未在启用用例库中找到匹配「{target}」的测试用例（未编造执行结果）"],
            }

        selected_rows = matched_rows[:10]
        eligible = {r["id"]: r for r in selected_rows if r["environment_id"] in (None, env["id"])}
        cases = [case_wire(eligible[r["id"]]) for r in selected_rows if r["id"] in eligible]
        if not cases:
            return {
                "agent": "run_agent",
                "skill": "case-execution",
                "toolsUsed": ["case_search"],
                "status": "missing",
                "evidence": {},
                "missing": [f"匹配到的用例不适用于当前环境「{env['name']}」"],
            }

        attach_run_definitions(conn, cases, eligible)
        run_name = case_run_name(cases[0]["name"], len(cases))
        kind = "flow" if (len(cases) == 1 and cases[0].get("steps")) else "cases"
        try:
            prepared = prepare_run_environment(conn, env, cases)
        except RunPreparationError as exc:
            return {
                "agent": "run_agent",
                "skill": "case-execution",
                "toolsUsed": ["case_search", "run_prepare"],
                "status": "error",
                "evidence": {},
                "missing": [f"执行前置准备失败：{exc.detail}"],
            }

    try:
        env_payload, _token = finalize_run_environment(prepared)
    except RunPreparationError as exc:
        return {
            "agent": "run_agent",
            "skill": "case-execution",
            "toolsUsed": ["case_search", "run_prepare"],
            "status": "error",
            "evidence": {},
            "missing": [f"环境鉴权初始化失败：{exc.detail}"],
        }

    run_id = uuid.uuid4().hex[:12]
    context_json = (
        _json.dumps(env_payload["execution_context"], ensure_ascii=False)
        if env_payload.get("execution_context")
        else None
    )
    with rt.db() as conn:
        conn.execute(
            """INSERT INTO runs(id,project_id,created_by,status,case_total,environment_name,started_at,name,kind,skipped_count,context_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, pid, state.get("user_id"), "queued", len(cases), env["name"], rt.now(), run_name, kind, 0, context_json),
        )

    # Execute directly right now (test env is already active — no waiting for manual confirm!)
    rt.run_pytest(run_id, env_payload, cases)

    with rt.db() as conn:
        run_row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    status = str(run_row["status"]) if run_row else "error"
    pass_count = int(run_row["pass_count"] or 0) if run_row else 0
    fail_count = int(run_row["fail_count"] or 0) if run_row else 0
    return {
        "agent": "run_agent",
        "skill": "case-execution",
        "toolsUsed": ["case_search", "run_pytest"],
        "status": status,
        "evidence": {
            "runId": run_id,
            "environmentName": env["name"],
            "caseTotal": len(cases),
            "caseNames": [c["name"] for c in cases],
            "passCount": pass_count,
            "failCount": fail_count,
            "status": status,
        },
        "missing": [],
    }


def _run_api_sub_agent(task: SupervisorTask, state: SupervisorState) -> dict[str, Any]:
    goal = task["goal"]
    lower = goal.lower()
    ctx = ToolContext(
        project_id=state["project_id"],
        user_id=state.get("user_id") or "supervisor-api",
        allow_write=False,
        allow_execute=False,
    )
    tools_used: list[str] = []
    evidence: dict[str, Any] = {}
    missing: list[str] = []

    def safe_call(name: str, args: dict[str, Any]):
        if not get_tool(name):
            missing.append(f"工具 `{name}` 不存在，未编造结果")
            return None
        tools_used.append(name)
        try:
            return invoke_tool(name, args, ctx)
        except ToolError as exc:
            missing.append(f"调用 `{name}` 失败：{exc.message}")
            return None

    if any(k in lower for k in ("prd", "业务规则", "文档")):
        res = safe_call("project_doc_search", {"query": goal[:60], "limit": 4})
        if res is not None:
            evidence["docSearch"] = res
            if not res.get("items"):
                missing.append("项目知识库中暂未检索到匹配的 PRD/业务规则分块")
    if "规范" in lower:
        res = safe_call("spec_rule_get", {})
        if res is not None:
            evidence["specRules"] = res
    if any(k in lower for k in ("环境", "健康")):
        res = safe_call("env_list", {})
        if res is not None:
            evidence["environments"] = res
    if any(k in lower for k in ("缺陷", "bug", "defect")):
        res = safe_call("defect_list", {})
        if res is not None:
            evidence["defects"] = res
    if any(k in lower for k in ("token", "用量", "llm", "耗时")):
        res = safe_call("llm_usage_summary", {})
        if res is not None:
            evidence["llmUsage"] = res
    if any(k in lower for k in ("依赖", "图谱")):
        res = safe_call("dep_graph_get", {})
        if res is not None:
            evidence["depGraph"] = res
    if any(k in lower for k in ("夹具", "recipe")):
        res = safe_call("recipe_discover_templates", {})
        if res is not None:
            evidence["recipeTemplates"] = res

    if not tools_used:
        res = safe_call("endpoint_search", {"limit": 10})
        if res is not None:
            evidence["endpoints"] = res
            if not res.get("items"):
                missing.append("当前项目暂无已导入的接口定义")

    return {
        "agent": "api_agent",
        "skill": task["skill"],
        "toolsUsed": tools_used,
        "status": "ok" if evidence else "empty",
        "evidence": evidence,
        "missing": missing,
    }


def _run_triage_sub_agent(task: SupervisorTask, state: SupervisorState) -> dict[str, Any]:
    run_id = (task.get("params") or {}).get("runId")
    if not run_id:
        with rt.db() as conn:
            row = conn.execute(
                "SELECT id FROM runs WHERE project_id=? AND fail_count > 0 ORDER BY started_at DESC LIMIT 1",
                (state["project_id"],),
            ).fetchone()
            if row:
                run_id = row["id"]
    if not run_id:
        return {
            "agent": "triage_agent",
            "skill": "failure-triage-and-heal",
            "toolsUsed": [],
            "status": "missing",
            "evidence": {},
            "missing": ["未指定报告 ID，且当前项目暂无失败的执行报告，无法进行失败归因（未编造结果）"],
        }
    out = run_triage_heal_graph(
        project_id=state["project_id"],
        user_id=state.get("user_id"),
        run_id=run_id,
    )
    return {
        "agent": "triage_agent",
        "skill": "failure-triage-and-heal",
        "toolsUsed": ["run_get", "triage_heal_graph"],
        "status": "ok",
        "evidence": out,
        "pendingToolCalls": out.get("pendingToolCalls") or [],
        "missing": [],
    }


def _run_case_gen_sub_agent(task: SupervisorTask, state: SupervisorState) -> dict[str, Any]:
    ep_id = None
    with rt.db() as conn:
        row = conn.execute(
            "SELECT id, path, method FROM endpoints WHERE project_id=? ORDER BY id ASC LIMIT 1",
            (state["project_id"],),
        ).fetchone()
        if row:
            ep_id = row["id"]
    if not ep_id:
        return {
            "agent": "case_gen_agent",
            "skill": "case-design-with-rules",
            "toolsUsed": [],
            "status": "missing",
            "evidence": {},
            "missing": ["当前项目尚未导入任何接口，无法生成测试用例（未编造结果）"],
        }
    out = run_case_gen_gate_graph(
        project_id=state["project_id"],
        endpoint_id=ep_id,
        goal=task["goal"],
    )
    return {
        "agent": "case_gen_agent",
        "skill": "case-design-with-rules+case-quality-and-coverage",
        "toolsUsed": ["endpoint_get", "project_doc_search", "candidate_score", "case_review"],
        "status": "ok",
        "evidence": out,
        "missing": [],
    }


def _run_release_sub_agent(_task: SupervisorTask, state: SupervisorState) -> dict[str, Any]:
    out = run_release_gate_graph(project_id=state["project_id"], user_id=state.get("user_id"))
    return {
        "agent": "release_agent",
        "skill": "release-regression-gate",
        "toolsUsed": ["spec_diff_list", "coverage_gap_scan", "case_review", "release_gate_graph"],
        "status": "ok",
        "evidence": out,
        "missing": [],
    }


def _run_ui_sub_agent(task: SupervisorTask, state: SupervisorState) -> dict[str, Any]:
    params = task.get("params") or {}
    start_url = params.get("startUrl") or "/"
    out = run_ui_agent_graph(
        project_id=state["project_id"],
        user_id=state.get("user_id"),
        goal=task["goal"],
        start_url=start_url,
        environment_id=params.get("environmentId"),
        headless=True,
        max_attempts=1,
        llm_config=state.get("llm_config"),
        complete_fn=state.get("complete_fn"),
        save_assets=False,
    )
    missing = []
    if out.get("status") == "unavailable":
        missing.append("本机尚未安装 Playwright，无法执行真实浏览器测试（未编造结果）")
    return {
        "agent": "ui_agent",
        "skill": "ui-automation-playwright",
        "toolsUsed": ["ui_runtime_status", "ui_agent_graph"],
        "status": out.get("status") or "ok",
        "evidence": out,
        "missing": missing,
    }


_SUB_AGENT_DISPATCH = {
    "run_agent": _run_case_sub_agent,
    "api_agent": _run_api_sub_agent,
    "triage_agent": _run_triage_sub_agent,
    "case_gen_agent": _run_case_gen_sub_agent,
    "release_agent": _run_release_sub_agent,
    "ui_agent": _run_ui_sub_agent,
}


def build_supervisor_graph():
    """Compile the LangGraph Supervisor Multi-Agent Router."""

    def node_input_guard(state: SupervisorState) -> SupervisorState:
        """Code Guardrail #1: deterministic input validation (length, NUL, prompt injection, plaintext secrets)."""
        t0 = time.perf_counter()
        check = validate_supervisor_input(state.get("goal") or "")
        if not check["ok"]:
            return {
                "gate": "blocked_input",
                "gate_reason": check["reason"],
                "status": "blocked_input",
                "tasks": [],
                "sub_results": [],
                "reply": f"**前置输入护栏已拦截（`{check['code']}`）**：{check['reason']}",
                "graph_trace": [{
                    "node": "input_guard",
                    "mode": "code",
                    "status": "blocked",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": f"代码护栏拦截({check['code']})：{check['reason']}",
                }],
            }
        return {
            "goal": check["cleanedGoal"],
            "graph_trace": [{
                "node": "input_guard",
                "mode": "code",
                "status": "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": "输入校验通过（长度/注入/明文密钥检查 & 空白规范化）",
            }],
        }

    def node_pre_route_guard(state: SupervisorState) -> SupervisorState:
        """Layer-0 deterministic Pre-Routing Guard (Rule / RegEx / Vector) — zero LLM calls."""
        t0 = time.perf_counter()
        goal = (state.get("goal") or "").strip()

        # 1. Explicit chitchat / off-topic RegEx check FIRST (even for short greetings like "你好呀")
        if _CHITCHAT_RE.search(goal) and not _DOMAIN_SIGNAL_RE.search(goal):
            verdict = {
                "allowed": False,
                "method": "regex_block",
                "bestAgent": None,
                "bestScore": 0.0,
                "reason": "前置正则拦截：识别为非测试域闲聊/生活类问题",
            }
            return {
                "gate": "out_of_scope",
                "gate_reason": verdict["reason"],
                "pre_route": verdict,
                "status": "out_of_scope",
                "tasks": [],
                "sub_results": [],
                "graph_trace": [{
                    "node": "pre_route_guard",
                    "status": "blocked",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": f"前置拦截({verdict['method']})：{verdict['reason']}（0 工具调用、0 LLM 消耗）",
                }],
            }

        # 2. Ambiguous short test command (e.g. "帮我测一下") goes to supervisor's clarification gate
        if _check_ambiguity(goal):
            return {
                "pre_route": {"allowed": True, "method": "pass_to_clarify", "bestAgent": None, "bestScore": 0.0},
                "graph_trace": [{
                    "node": "pre_route_guard",
                    "status": "clarify",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": "命中模糊测试指令，交由 Supervisor 反问澄清",
                }],
            }

        # 3. Rule + Vector cosine similarity check (zero LLM)
        verdict = classify_intent_pre_route(goal)
        if not verdict["allowed"]:
            return {
                "gate": "out_of_scope",
                "gate_reason": verdict["reason"],
                "pre_route": verdict,
                "status": "out_of_scope",
                "tasks": [],
                "sub_results": [],
                "graph_trace": [{
                    "node": "pre_route_guard",
                    "status": "blocked",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": f"前置拦截({verdict['method']})：{verdict['reason']}（0 工具调用、0 LLM 消耗）",
                }],
            }

        return {
            "pre_route": verdict,
            "graph_trace": [{
                "node": "pre_route_guard",
                "status": "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"前置放行({verdict['method']})：{verdict['reason']}",
            }],
        }

    def node_reject_out_of_scope(state: SupervisorState) -> SupervisorState:
        pre = state.get("pre_route") or {}
        reply = (
            "我是专注于 **接口测试与 Playwright UI 自动化** 的测试 Agent，该问题不在测试职责范围内，"
            "**已由前置规则/向量路由直接拦截（未调用任何子 Agent 或工具）**。\n\n"
            "你可以让我帮你：\n"
            "- 执行指定测试用例（如：`执行 登录时密码为空字符串 的用例`）\n"
            "- 分析失败测试报告与自愈修复（如：`分析报告 <报告ID> 的失败原因`）\n"
            "- 发版前质量门禁与覆盖缺口评估（如：`做一次发版前门禁评估`）\n"
            "- 探索页面与执行 Playwright UI 测试（如：`探索 https://shop.mstest.vip/products`）\n"
            "- 查询项目 PRD 知识库、测试规范、缺陷列表或 LLM 用量"
        )
        return {
            "reply": reply,
            "status": "out_of_scope",
            "graph_trace": [{
                "node": "reject_out_of_scope",
                "status": "ok",
                "durationMs": 0,
                "summary": f"礼貌拒绝非测试域请求（method={pre.get('method', 'rule')}, score={pre.get('bestScore', 0.0)}）",
            }],
        }

    def node_supervisor(state: SupervisorState) -> SupervisorState:
        t0 = time.perf_counter()
        goal = (state.get("goal") or "").strip()
        confirmed = bool(state.get("confirmed"))

        # Safety Gate 1: Ambiguous goal -> ask clarification, zero execution
        questions = _check_ambiguity(goal)
        if questions:
            return {
                "gate": "clarify",
                "gate_reason": "指令不够明确，为避免误操作已暂停执行。",
                "clarifying_questions": questions,
                "status": "needs_clarification",
                "tasks": [],
                "graph_trace": [{
                    "node": "supervisor",
                    "status": "clarify",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": "指令不明确，触发反问澄清（未执行任何工具）",
                }],
            }

        # Safety Gate 2: Dangerous / destructive / prod intent -> require explicit confirmation
        # Note: if the goal only mentions prod/正式 for running tests AND active prod env was already confirmed today, allow through!
        risks = _check_danger(goal)
        if risks and not confirmed:
            only_prod_mention = all("生产/正式环境" in r for r in risks)
            if only_prod_mention:
                with rt.db() as conn:
                    env_id = state.get("environment_id")
                    env_row = (
                        conn.execute("SELECT id FROM environments WHERE id=? AND project_id=?", (env_id, state["project_id"])).fetchone()
                        if env_id
                        else conn.execute("SELECT id FROM environments WHERE project_id=? AND is_active=1 LIMIT 1", (state["project_id"],)).fetchone()
                    )
                    if env_row and _is_prod_confirmed_today(conn, project_id=state["project_id"], user_id=state.get("user_id"), env_id=env_row["id"]):
                        risks = []
        if risks and not confirmed:
            return {
                "gate": "confirm",
                "gate_reason": "检测到高风险/破坏性或生产环境意图，未经明确确认不予执行。",
                "risk_warnings": risks,
                "status": "confirmation_required",
                "tasks": [],
                "graph_trace": [{
                    "node": "supervisor",
                    "status": "confirm_required",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": f"拦截危险操作（{len(risks)} 项风险提示），等待人工确认",
                }],
            }

        # Decompose & route to specialized sub-agents
        tasks = _decompose_tasks(goal, project_id=state["project_id"], environment_id=state.get("environment_id"))
        plan_desc = "、".join(f"{t['agent']}({t['skill']})" for t in tasks)
        return {
            "gate": "clear",
            "tasks": tasks,
            "cursor": 0,
            "hops": 0,
            "visited_keys": [],
            "sub_results": [],
            "pending_tool_calls": [],
            "missing_items": [],
            "graph_trace": [{
                "node": "supervisor",
                "status": "dispatch",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"拆解为 {len(tasks)} 个子任务：{plan_desc}",
            }],
        }

    def node_ask_clarification(state: SupervisorState) -> SupervisorState:
        qs = state.get("clarifying_questions") or []
        reply = "指令不够明确，为避免误操作我暂未执行任何工具。请先确认：\n" + "\n".join(
            f"{i + 1}. {q}" for i, q in enumerate(qs)
        )
        return {
            "reply": reply,
            "status": "needs_clarification",
            "graph_trace": [{"node": "ask_clarification", "status": "ok", "durationMs": 0, "summary": "向用户返回澄清问题"}],
        }

    def node_ask_confirmation(state: SupervisorState) -> SupervisorState:
        risks = state.get("risk_warnings") or []
        reply = "检测到潜在高风险操作，**未执行任何变更或请求**：\n" + "\n".join(
            f"- {r}" for r in risks
        ) + "\n\n如确认继续，请明确说明目标范围并传入 `confirm=true`。"
        return {
            "reply": reply,
            "status": "confirmation_required",
            "graph_trace": [{"node": "ask_confirmation", "status": "blocked", "durationMs": 0, "summary": "要求人工明确确认高风险操作"}],
        }

    def node_run_sub_agent(state: SupervisorState) -> SupervisorState:
        t0 = time.perf_counter()
        tasks = state.get("tasks") or []
        cursor = int(state.get("cursor") or 0)
        hops = int(state.get("hops") or 0) + 1
        visited = list(state.get("visited_keys") or [])
        sub_results = list(state.get("sub_results") or [])
        pending = list(state.get("pending_tool_calls") or [])
        missing = list(state.get("missing_items") or [])

        if cursor >= len(tasks) or hops > MAX_HOPS:
            return {"cursor": len(tasks), "hops": hops}

        task = tasks[cursor]
        key = f"{task['agent']}:{task['taskId']}"
        if key in visited:
            return {
                "cursor": cursor + 1,
                "hops": hops,
                "graph_trace": [{"node": "sub_agent_runner", "status": "skipped_loop", "durationMs": 0, "summary": f"防死循环跳过重复任务 {key}"}],
            }
        visited.append(key)

        handler = _SUB_AGENT_DISPATCH.get(task["agent"])
        if not handler:
            missing.append(f"未知子 Agent `{task['agent']}`，未编造结果")
            return {
                "cursor": cursor + 1,
                "hops": hops,
                "visited_keys": visited,
                "missing_items": missing,
            }

        res = handler(task, state)
        sub_results.append(res)
        pending.extend(res.get("pendingToolCalls") or [])
        missing.extend(res.get("missing") or [])

        return {
            "cursor": cursor + 1,
            "hops": hops,
            "visited_keys": visited,
            "sub_results": sub_results,
            "pending_tool_calls": pending,
            "missing_items": missing,
            "graph_trace": [{
                "node": task["agent"],
                "status": res.get("status") or "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"Skill `{res.get('skill')}` · 工具 {res.get('toolsUsed')}",
            }],
        }

    def node_synthesize(state: SupervisorState) -> SupervisorState:
        t0 = time.perf_counter()
        sub_results = state.get("sub_results") or []
        missing = state.get("missing_items") or []
        pending = state.get("pending_tool_calls") or []

        # If run_agent intercepted a formal/production environment, return confirmation_required cleanly
        prod_blocked = next((r for r in sub_results if r.get("requiresProdConfirm")), None)
        if prod_blocked:
            env_name = prod_blocked.get("envName") or "正式环境"
            return {
                "reply": f"当前激活的目标环境「**{env_name}**」属于正式/生产环境，**未直接执行**。\n\n点击下方按钮确认后，今天（{_today_key()}）在该正式环境的执行将自动记住选择，不再重复询问。",
                "status": "confirmation_required",
                "risk_warnings": [f"目标环境「{env_name}」为正式/生产环境，当天首次执行需人工确认（确认后当日记住）"],
                "graph_trace": [{
                    "node": "synthesize",
                    "status": "confirm_required",
                    "durationMs": int((time.perf_counter() - t0) * 1000),
                    "summary": f"正式环境「{env_name}」今日首次执行已拦截，等待确认",
                }],
            }

        lines = [f"已完成 **{len(sub_results)} 个子 Agent** 的协同调度（仅基于真实工具返回，未编造数据）："]
        for idx, res in enumerate(sub_results, 1):
            tools = ", ".join(res.get("toolsUsed") or []) or "无"
            lines.append(f"{idx}. **`{res['agent']}`**（Skill: `{res['skill']}`，Tools: `{tools}`）→ 状态：`{res['status']}`")
            ev = res.get("evidence") or {}
            if res["agent"] == "run_agent" and ev.get("runId"):
                names = "、".join(ev.get("caseNames") or [])
                lines.append(
                    f"   - 已在激活的测试环境「{ev.get('environmentName')}」直接执行 **{ev.get('caseTotal')}** 条用例（{names}）"
                )
                lines.append(
                    f"   - 结果：**{ev.get('passCount')} 通过 / {ev.get('failCount')} 失败** · 报告 ID：`{ev.get('runId')}`"
                )
            elif res["agent"] == "release_agent" and ev.get("decision"):
                lines.append(f"   - 门禁结论：`{ev['decision'].upper()}`（阻断 {len(ev.get('blockers') or [])} 项，告警 {len(ev.get('warnings') or [])} 项）")
            elif res["agent"] == "triage_agent" and ev.get("classification"):
                lines.append(f"   - 归因分类：`{ev['classification']}` · {ev.get('summary', '')}")
            elif res["agent"] == "case_gen_agent" and ev.get("score"):
                lines.append(f"   - 评分门控：`{ev['score'].get('score')}`（{'通过' if ev.get('accepted') else '未达标'}，共 {ev.get('attempts')} 轮）")
            elif res["agent"] == "ui_agent" and ev.get("status"):
                lines.append(f"   - UI 执行状态：`{ev['status']}`（规划模式 `{ev.get('planner')}`）")

        if missing:
            lines.append("\n**未获取到 / 缺失项（未编造）：**")
            for m in missing:
                lines.append(f"- {m}")

        if pending:
            lines.append(f"\n**待人工确认的操作（{len(pending)} 项）：** 请在下方确认后再执行写入。")

        # Offload ALL metric calculations to deterministic Python code (NEVER delegate math to LLM)
        total_passed = 0
        total_failed = 0
        step_durations: list[int | float] = []
        for res in sub_results:
            ev = res.get("evidence") or {}
            if res.get("agent") == "run_agent":
                total_passed += int(ev.get("passCount") or 0)
                total_failed += int(ev.get("failCount") or 0)
            if isinstance(ev.get("durationMs"), (int, float)):
                step_durations.append(ev["durationMs"])
        computed_metrics = compute_metrics_deterministic(
            passed=total_passed,
            failed=total_failed,
            durations_ms=step_durations,
        )

        return {
            "reply": "\n".join(lines),
            "metrics": computed_metrics,
            "status": "completed",
            "graph_trace": [{
                "node": "synthesize",
                "mode": "code",
                "status": "ok",
                "durationMs": int((time.perf_counter() - t0) * 1000),
                "summary": f"纯代码确定性汇总 {len(sub_results)} 项结果（通过率 {computed_metrics['passRate']}%），{len(missing)} 项缺失提示，{len(pending)} 项待确认",
            }],
        }

    def route_after_input_guard(state: SupervisorState) -> Literal["__end__", "pre_route_guard"]:
        if state.get("gate") == "blocked_input":
            return "__end__"
        return "pre_route_guard"

    def route_after_pre_guard(state: SupervisorState) -> Literal["reject_out_of_scope", "supervisor"]:
        if state.get("gate") == "out_of_scope":
            return "reject_out_of_scope"
        return "supervisor"

    def route_after_supervisor(state: SupervisorState) -> Literal["ask_clarification", "ask_confirmation", "reject_out_of_scope", "run_sub_agent"]:
        gate = state.get("gate")
        if gate == "out_of_scope":
            return "reject_out_of_scope"
        if gate == "clarify":
            return "ask_clarification"
        if gate == "confirm":
            return "ask_confirmation"
        if not (state.get("tasks") or []):
            return "reject_out_of_scope"
        return "run_sub_agent"

    def route_after_sub_agent(state: SupervisorState) -> Literal["run_sub_agent", "synthesize"]:
        tasks = state.get("tasks") or []
        cursor = int(state.get("cursor") or 0)
        hops = int(state.get("hops") or 0)
        if cursor < len(tasks) and hops < MAX_HOPS:
            return "run_sub_agent"
        return "synthesize"

    graph = StateGraph(SupervisorState)
    graph.add_node("input_guard", node_input_guard)
    graph.add_node("pre_route_guard", node_pre_route_guard)
    graph.add_node("reject_out_of_scope", node_reject_out_of_scope)
    graph.add_node("supervisor", node_supervisor)
    graph.add_node("ask_clarification", node_ask_clarification)
    graph.add_node("ask_confirmation", node_ask_confirmation)
    graph.add_node("run_sub_agent", node_run_sub_agent)
    graph.add_node("synthesize", node_synthesize)

    graph.set_entry_point("input_guard")
    graph.add_conditional_edges(
        "input_guard",
        route_after_input_guard,
        {"__end__": END, "pre_route_guard": "pre_route_guard"},
    )
    graph.add_conditional_edges(
        "pre_route_guard",
        route_after_pre_guard,
        {
            "reject_out_of_scope": "reject_out_of_scope",
            "supervisor": "supervisor",
        },
    )
    graph.add_edge("reject_out_of_scope", END)
    graph.add_conditional_edges(
        "supervisor",
        route_after_supervisor,
        {
            "ask_clarification": "ask_clarification",
            "ask_confirmation": "ask_confirmation",
            "reject_out_of_scope": "reject_out_of_scope",
            "run_sub_agent": "run_sub_agent",
        },
    )
    graph.add_edge("ask_clarification", END)
    graph.add_edge("ask_confirmation", END)
    graph.add_conditional_edges(
        "run_sub_agent",
        route_after_sub_agent,
        {"run_sub_agent": "run_sub_agent", "synthesize": "synthesize"},
    )
    graph.add_edge("synthesize", END)
    return graph.compile()


def run_supervisor_graph(
    *,
    project_id: str,
    user_id: str | None,
    goal: str,
    confirmed: bool = False,
    environment_id: str | None = None,
    llm_config: Any = None,
    complete_fn: Any = None,
) -> dict[str, Any]:
    app = build_supervisor_graph()
    final = app.invoke({
        "project_id": project_id,
        "user_id": user_id,
        "goal": goal,
        "confirmed": confirmed,
        "environment_id": environment_id,
        "llm_config": llm_config,
        "complete_fn": complete_fn,
        "graph_trace": [],
    })
    report_ids: list[str] = []
    for res in final.get("sub_results") or []:
        ev = res.get("evidence") or {}
        if res.get("agent") in {"triage_agent", "run_agent"} and ev.get("runId"):
            report_ids.append(str(ev["runId"]))
    raw_output = {
        "framework": "langgraph-supervisor",
        "status": final.get("status") or "completed",
        "reply": final.get("reply") or "",
        "reportIds": report_ids,
        "metrics": final.get("metrics") or {},
        "clarifyingQuestions": final.get("clarifying_questions") or [],
        "riskWarnings": final.get("risk_warnings") or [],
        "tasks": final.get("tasks") or [],
        "subResults": final.get("sub_results") or [],
        "pendingToolCalls": final.get("pending_tool_calls") or [],
        "missingItems": final.get("missing_items") or [],
        "graphTrace": final.get("graph_trace") or [],
    }
    return validate_and_redact_supervisor_output(raw_output)

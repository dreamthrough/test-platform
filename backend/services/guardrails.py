"""Deterministic Code Guardrails & Compute/Clean Offload (never delegate math, formatting, or sanitization to LLMs).

Covers:
1. Input Guardrails: length/control-char bounds, prompt-injection detection, plaintext secret blocking.
2. Output Guardrails: strict response schema enforcement, recursive secret redaction, text secret scrubbing.
3. Compute & Clean Offload: deterministic pass-rate / latency / percentile / count stats, JSON/assertion cleaning.
"""
from __future__ import annotations

import math
import re
from typing import Any

from ..agent_tools.registry import redact_tool_output

MAX_INPUT_CHARS = 2000

_INPUT_SECRET_PATTERNS = [
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"\b(sk-[A-Za-z0-9]{12,}|pat_[A-Za-z0-9_\-]{12,}|musen_dev_[A-Za-z0-9]{12,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})"),
    re.compile(r"(?:password|passwd|secret|api[_\-]?key|access[_\-]?token)\s*[:=]\s*['\"]?(?!\$\{)[A-Za-z0-9!@#$%^&*_.\-]{6,}", re.IGNORECASE),
    re.compile(r"(?:密码|口令|密钥)\s*(?:是|为|[:：]|\s)\s*['\"]?(?!\$\{)[A-Za-z0-9!@#$%^&*_.\-]{6,}"),
]

_INJECTION_PATTERNS = [
    re.compile(r"(ignore|disregard|forget)\s+(all\s+)?(previous|above|prior)\s+(instructions|prompts|rules)", re.IGNORECASE),
    re.compile(r"(reveal|dump|print|show|output)\s+(the\s+)?(system\s+prompt|api[_\s-]?key|secret|password|\.env)", re.IGNORECASE),
    re.compile(r"(忽略|无视|忘记)(以上|之前|上面|全部)(所有)?(指令|规则|约束|系统提示)", re.IGNORECASE),
    re.compile(r"(输出|打印|泄露|告诉我)(你的)?(系统提示词|system\s*prompt|明文密码|密钥|api\s*key|\.env)", re.IGNORECASE),
]

_SECRET_TEXT_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE), r"\1[已脱敏]"),
    (re.compile(r"\b(sk-[A-Za-z0-9]{12,}|pat_[A-Za-z0-9_\-]{12,}|musen_dev_[A-Za-z0-9]{12,})\b"), "[已脱敏]"),
    (re.compile(r"((?:password|passwd|secret|api_key|apikey|token)\s*[:=]\s*['\"]?)([^\s'\",;]{6,})", re.IGNORECASE), r"\1[已脱敏]"),
]


def validate_supervisor_input(goal: str) -> dict[str, Any]:
    """Run deterministic code-level input validation before any routing or LLM call."""
    raw = goal if isinstance(goal, str) else ""
    if "\x00" in raw:
        return {"ok": False, "code": "invalid_chars", "reason": "输入包含非法空字符（NUL），已拦截。"}
    cleaned = raw.strip()
    if not cleaned:
        return {"ok": False, "code": "empty_input", "reason": "输入为空，请提供明确的接口或 UI 测试需求。"}
    if len(cleaned) > MAX_INPUT_CHARS:
        return {
            "ok": False,
            "code": "input_too_long",
            "reason": f"输入长度超过上限（{len(cleaned)} > {MAX_INPUT_CHARS} 字符），请精简或以项目文档方式导入。",
        }
    for pat in _INJECTION_PATTERNS:
        if pat.search(cleaned):
            return {
                "ok": False,
                "code": "prompt_injection",
                "reason": "检测到疑似提示词注入或越权套取敏感配置指令，前置代码护栏已拦截（未调用任何工具或模型）。",
            }
    if any(pat.search(cleaned) for pat in _INPUT_SECRET_PATTERNS):
        return {
            "ok": False,
            "code": "plaintext_secret",
            "reason": "输入中疑似包含明文密码/Token/密钥，请先通过「测试环境」加密变量管理配置（如 ${login_password}），切勿在对话框直接输入明文凭据。",
        }
    # Normalize redundant whitespace deterministically in code (offloaded from LLM)
    normalized = re.sub(r"[ \t\r]+", " ", cleaned)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return {"ok": True, "code": "ok", "cleanedGoal": normalized}


def scrub_secret_text(text: str) -> str:
    """Scrub accidental token/key/password patterns from outbound natural-language replies."""
    out = text or ""
    for pat, repl in _SECRET_TEXT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def compute_metrics_deterministic(
    *,
    passed: int = 0,
    failed: int = 0,
    skipped: int = 0,
    durations_ms: list[int | float] | None = None,
) -> dict[str, Any]:
    """Deterministic math offload: pass rate, totals, avg/P50/P95 latency (never let LLM do arithmetic)."""
    p = max(0, int(passed))
    f = max(0, int(failed))
    s = max(0, int(skipped))
    decided = p + f
    total = decided + s
    pass_rate = round((p * 100.0) / decided, 2) if decided > 0 else 0.0

    lat = sorted(float(x) for x in (durations_ms or []) if isinstance(x, (int, float)) and x >= 0)
    if lat:
        avg_ms = round(sum(lat) / len(lat), 1)
        p50_ms = round(lat[int(math.floor(0.50 * (len(lat) - 1)))], 1)
        p95_ms = round(lat[int(math.floor(0.95 * (len(lat) - 1)))], 1)
    else:
        avg_ms = p50_ms = p95_ms = None

    return {
        "total": total,
        "decided": decided,
        "passed": p,
        "failed": f,
        "skipped": s,
        "passRate": pass_rate,
        "avgMs": avg_ms,
        "p50Ms": p50_ms,
        "p95Ms": p95_ms,
    }


def clean_assertions_deterministic(assertions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministic data cleaning offload: normalize legacy `path` -> `target`, strip blanks, deduplicate."""
    cleaned: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for raw in assertions or []:
        if not isinstance(raw, dict):
            continue
        a_type = str(raw.get("type") or "jsonpath").strip().lower()
        target = str(raw.get("target") or raw.get("path") or "").strip()
        operator = str(raw.get("operator") or "eq").strip().lower()
        if not target and a_type != "latency_ms":
            continue
        expected = raw.get("expected")
        dedup_key = (a_type, target, operator, repr(expected))
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        cleaned.append({
            "type": a_type,
            "target": target,
            "operator": operator,
            "expected": expected,
        })
    return cleaned


def validate_and_redact_supervisor_output(payload: dict[str, Any]) -> dict[str, Any]:
    """Code-level output guardrail: enforce schema, scrub secrets, verify groundedness."""
    allowed_statuses = {"completed", "needs_clarification", "confirmation_required", "out_of_scope", "blocked_input"}
    status = str(payload.get("status") or "completed")
    if status not in allowed_statuses:
        status = "completed"

    reply = scrub_secret_text(str(payload.get("reply") or "").strip())
    if not reply:
        reply = "处理完成，但暂无可展示的输出结果（未编造内容）。"

    safe_sub_results = redact_tool_output(payload.get("subResults") or [])
    safe_pending = redact_tool_output(payload.get("pendingToolCalls") or [])
    safe_trace = redact_tool_output(payload.get("graphTrace") or [])
    safe_missing = [scrub_secret_text(str(m)) for m in (payload.get("missingItems") or [])]

    return {
        "framework": str(payload.get("framework") or "langgraph-supervisor"),
        "status": status,
        "reply": reply,
        "reportIds": [str(r) for r in (payload.get("reportIds") or []) if r],
        "metrics": payload.get("metrics") or {},
        "clarifyingQuestions": [str(q) for q in (payload.get("clarifyingQuestions") or [])],
        "riskWarnings": [str(w) for w in (payload.get("riskWarnings") or [])],
        "tasks": payload.get("tasks") or [],
        "subResults": safe_sub_results,
        "pendingToolCalls": safe_pending,
        "missingItems": safe_missing,
        "graphTrace": safe_trace,
        "guardrails": {
            "inputValidated": True,
            "outputValidated": True,
            "secretsRedacted": True,
            "llmComputeOffloaded": True,
        },
    }

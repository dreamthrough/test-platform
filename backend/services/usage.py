"""Lightweight LLM call usage ledger for cost & latency observability."""
from __future__ import annotations

import uuid
from typing import Any

from ..runtime import rt


def record_llm_usage(
    *,
    project_id: str,
    model: str,
    stage: str,
    prompt_chars: int,
    completion_chars: int,
    latency_ms: int,
    ok: bool = True,
) -> None:
    est_tokens = max(1, (max(0, prompt_chars) + max(0, completion_chars)) // 4) if (prompt_chars or completion_chars) else 0
    try:
        with rt.db() as conn:
            conn.execute(
                """INSERT INTO llm_usage
                   (id, project_id, model, stage, prompt_chars, completion_chars, est_tokens, latency_ms, ok, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    uuid.uuid4().hex[:12],
                    project_id,
                    (model or "unknown")[:120],
                    (stage or "chat")[:60],
                    max(0, int(prompt_chars)),
                    max(0, int(completion_chars)),
                    est_tokens,
                    max(0, int(latency_ms)),
                    1 if ok else 0,
                    rt.now(),
                ),
            )
    except Exception:
        # Never block user workflows if telemetry logging fails.
        pass


def summarize_llm_usage(connection, project_id: str, *, limit: int = 200) -> dict[str, Any]:
    rows = connection.execute(
        """SELECT model, stage, prompt_chars, completion_chars, est_tokens, latency_ms, ok, created_at
           FROM llm_usage WHERE project_id=?
           ORDER BY created_at DESC LIMIT ?""",
        (project_id, limit),
    ).fetchall()
    total_calls = len(rows)
    ok_calls = sum(1 for r in rows if r["ok"])
    total_tokens = sum(int(r["est_tokens"] or 0) for r in rows)
    avg_latency = round(sum(int(r["latency_ms"] or 0) for r in rows) / total_calls) if total_calls else 0
    by_stage: dict[str, dict[str, int]] = {}
    by_model: dict[str, dict[str, int]] = {}
    for r in rows:
        st = r["stage"] or "chat"
        b_st = by_stage.setdefault(st, {"calls": 0, "estTokens": 0})
        b_st["calls"] += 1
        b_st["estTokens"] += int(r["est_tokens"] or 0)
        md = r["model"] or "unknown"
        b_md = by_model.setdefault(md, {"calls": 0, "estTokens": 0})
        b_md["calls"] += 1
        b_md["estTokens"] += int(r["est_tokens"] or 0)
    return {
        "totalCalls": total_calls,
        "successCalls": ok_calls,
        "successRate": round(ok_calls * 100.0 / total_calls, 1) if total_calls else 0.0,
        "estTotalTokens": total_tokens,
        "avgLatencyMs": avg_latency,
        "byStage": by_stage,
        "byModel": by_model,
    }

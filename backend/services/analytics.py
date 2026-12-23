"""Project quality trends, P50/P95 endpoint latency, and flaky/failing case analytics."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from ..runtime import rt

BJ_TZ = timezone(timedelta(hours=8))


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 1)


def _date_key(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BJ_TZ).strftime("%Y-%m-%d")
    except ValueError:
        return str(iso_str)[:10] if len(str(iso_str)) >= 10 else None


def compute_project_trends(
    project_id: str,
    *,
    days: int = 14,
    environment_name: str | None = None,
) -> dict[str, Any]:
    window_days = max(1, min(90, int(days)))
    now_bj = datetime.now(BJ_TZ)
    dates = [(now_bj - timedelta(days=window_days - 1 - i)).strftime("%Y-%m-%d") for i in range(window_days)]
    date_set = set(dates)
    cutoff_utc = (datetime.now(timezone.utc) - timedelta(days=window_days + 1)).isoformat(timespec="seconds")

    with rt.db() as connection:
        if environment_name:
            rows = connection.execute(
                """SELECT id, status, case_total, pass_count, fail_count, environment_name, started_at, finished_at, results_json
                   FROM runs
                   WHERE project_id=? AND environment_name=? AND started_at >= ?
                   ORDER BY started_at ASC""",
                (project_id, environment_name, cutoff_utc),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT id, status, case_total, pass_count, fail_count, environment_name, started_at, finished_at, results_json
                   FROM runs
                   WHERE project_id=? AND started_at >= ?
                   ORDER BY started_at ASC""",
                (project_id, cutoff_utc),
            ).fetchall()

    daily_map: dict[str, dict[str, Any]] = {
        d: {"date": d, "runCount": 0, "caseTotal": 0, "passCount": 0, "failCount": 0, "passRate": None}
        for d in dates
    }

    all_latencies: list[float] = []
    endpoint_latencies: dict[str, dict[str, Any]] = {}
    case_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"caseId": "", "name": "", "method": "", "path": "", "passCount": 0, "failCount": 0, "total": 0}
    )

    total_runs = 0
    total_cases = 0
    total_passed = 0
    total_failed = 0

    for row in rows:
        day_key = _date_key(row["started_at"])
        if day_key not in date_set:
            continue
        if row["status"] in {"queued", "running"}:
            continue

        total_runs += 1
        ct = int(row["case_total"] or 0)
        pc = int(row["pass_count"] or 0)
        fc = int(row["fail_count"] or 0)
        total_cases += ct
        total_passed += pc
        total_failed += fc

        bucket = daily_map[day_key]
        bucket["runCount"] += 1
        bucket["caseTotal"] += ct
        bucket["passCount"] += pc
        bucket["failCount"] += fc

        try:
            results = json.loads(row["results_json"] or "[]")
        except (TypeError, ValueError):
            results = []
        for item in results if isinstance(results, list) else []:
            if not isinstance(item, dict):
                continue
            outcome = str(item.get("outcome") or "")
            cid = str(item.get("id") or item.get("name") or "")
            if cid:
                st = case_stats[cid]
                st["caseId"] = str(item.get("id") or "")
                st["name"] = str(item.get("name") or cid)
                st["method"] = str(item.get("method") or "")
                st["path"] = str(item.get("path") or "")
                st["total"] += 1
                if outcome == "passed":
                    st["passCount"] += 1
                elif outcome in ("failed", "error"):
                    st["failCount"] += 1

            # Collect single-request latency (plus nested flow steps if present)
            step_items = item.get("steps") if isinstance(item.get("steps"), list) and item.get("steps") else [item]
            for step in step_items:
                if not isinstance(step, dict):
                    continue
                dur = step.get("durationMs")
                if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur >= 0:
                    val = float(dur)
                    all_latencies.append(val)
                    method = str(step.get("method") or "").upper()
                    path = str(step.get("path") or "").partition("?")[0]
                    if method and path and method != "FLOW":
                        ep_key = f"{method} {path}"
                        ep_entry = endpoint_latencies.setdefault(
                            ep_key,
                            {"method": method, "path": path, "samples": []},
                        )
                        ep_entry["samples"].append(val)

    daily: list[dict[str, Any]] = []
    for d in dates:
        bucket = daily_map[d]
        bucket["passRate"] = round(bucket["passCount"] * 100.0 / bucket["caseTotal"], 1) if bucket["caseTotal"] > 0 else None
        daily.append(bucket)

    slowest_endpoints = []
    for entry in endpoint_latencies.values():
        samples = entry["samples"]
        slowest_endpoints.append({
            "method": entry["method"],
            "path": entry["path"],
            "sampleCount": len(samples),
            "avgMs": round(sum(samples) / len(samples), 1),
            "p50Ms": _percentile(samples, 50),
            "p95Ms": _percentile(samples, 95),
            "maxMs": round(max(samples), 1),
        })
    slowest_endpoints.sort(key=lambda item: (item["p95Ms"] or 0.0, item["avgMs"]), reverse=True)

    unstable_cases = []
    flaky_count = 0
    for st in case_stats.values():
        if st["failCount"] > 0:
            is_flaky = st["passCount"] > 0 and st["failCount"] > 0
            if is_flaky:
                flaky_count += 1
            unstable_cases.append({
                **st,
                "flaky": is_flaky,
                "failRate": round(st["failCount"] * 100.0 / st["total"], 1) if st["total"] else 0.0,
            })
    unstable_cases.sort(key=lambda item: (item["failCount"], item["failRate"]), reverse=True)

    return {
        "days": window_days,
        "environmentName": environment_name or "",
        "summary": {
            "totalRuns": total_runs,
            "totalCasesExecuted": total_cases,
            "passCount": total_passed,
            "failCount": total_failed,
            "avgPassRate": round(total_passed * 100.0 / total_cases, 1) if total_cases > 0 else None,
            "flakyCaseCount": flaky_count,
            "p50LatencyMs": _percentile(all_latencies, 50),
            "p95LatencyMs": _percentile(all_latencies, 95),
        },
        "daily": daily,
        "slowestEndpoints": slowest_endpoints[:8],
        "topFailingCases": unstable_cases[:8],
    }

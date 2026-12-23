"""Standalone Cron scheduler process for team-shared test plans.

Run via:
    python -m backend.scheduler
"""
from __future__ import annotations

import logging
import os
import signal
import time
from datetime import datetime, timezone
from typing import Any

from .runtime import rt
from .services.cron import cron_matches, cron_slot_key
from .services.plans import dispatch_plan_run

logger = logging.getLogger("interface_test.scheduler")


def tick_scheduler(now_utc: datetime | None = None) -> list[dict[str, Any]]:
    """Evaluate all enabled Cron test plans at `now_utc` and dispatch matching ones idempotently."""
    current = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with rt.db() as connection:
        plans = connection.execute(
            """SELECT id, project_id, name, cron_expr, timezone
               FROM test_plans
               WHERE enabled = 1 AND cron_expr IS NOT NULL AND cron_expr != ''""",
        ).fetchall()

    results: list[dict[str, Any]] = []
    for plan in plans:
        cron_expr = (plan["cron_expr"] or "").strip()
        if not cron_expr:
            continue
        tz_name = plan["timezone"] or "Asia/Shanghai"
        try:
            if not cron_matches(cron_expr, current, tz_name):
                continue
            slot_key = cron_slot_key(plan["id"], current, tz_name)
        except ValueError as exc:
            logger.warning("Skipping plan %s with invalid cron/tz: %s", plan["id"], exc)
            continue

        outcome = dispatch_plan_run(
            plan["id"],
            plan["project_id"],
            trigger_type="cron",
            triggered_by="scheduler",
            trigger_key=slot_key,
            metadata={"cronExpr": cron_expr, "timezone": tz_name, "slot": slot_key},
            background_tasks=None,
            raise_on_error=False,
        )
        results.append({"planId": plan["id"], "slotKey": slot_key, **outcome})
    return results


def run_scheduler_loop() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    poll_seconds = max(5.0, float(os.environ.get("SCHEDULER_POLL_SECONDS", "15")))
    stop = False

    def _handle_signal(_signum, _frame):
        nonlocal stop
        logger.info("Scheduler received shutdown signal; exiting after current tick.")
        stop = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info("Scheduler started (poll=%.1fs)", poll_seconds)
    while not stop:
        try:
            dispatched = tick_scheduler()
            for item in dispatched:
                if not item.get("deduplicated"):
                    logger.info(
                        "Plan %s slot=%s status=%s run=%s",
                        item["planId"],
                        item["slotKey"],
                        item.get("status"),
                        item.get("runId"),
                    )
        except Exception:
            logger.exception("Scheduler tick failed; will retry on next poll")
        time.sleep(poll_seconds)


if __name__ == "__main__":
    run_scheduler_loop()

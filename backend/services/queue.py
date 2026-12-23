"""Durable encrypted job queue backed by PostgreSQL SKIP LOCKED (and SQLite fallback)."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException

from .. import agent_tasks as tasks
from ..runtime import rt
from ..security.crypto import decrypt_secret, encrypt_secret


def worker_mode() -> str:
    raw = (os.environ.get("WORKER_MODE") or "").strip().lower()
    if raw in {"inline", "external"}:
        return raw
    return "external" if rt.current_database_url() else "inline"


def _lease_deadline(lease_seconds: int | None = None) -> str:
    ttl = lease_seconds if lease_seconds is not None else rt.SETTINGS.worker_lease_seconds
    return (datetime.now(timezone.utc) + timedelta(seconds=ttl)).isoformat(timespec="seconds")


def enqueue_job(
    connection,
    *,
    project_id: str,
    environment_id: str,
    run_id: str,
    env_payload: dict[str, Any],
    cases: list[dict[str, Any]],
    task_id: str | None = None,
    batch_id: str | None = None,
    login: tuple[Any, ...] | None = None,
) -> str:
    """Persist an encrypted job envelope inside the caller's transaction."""
    job_id = uuid.uuid4().hex[:16]
    envelope = {
        "env_payload": env_payload,
        "cases": cases,
        "login": list(login) if login is not None else None,
    }
    ciphertext = encrypt_secret(json.dumps(envelope, ensure_ascii=False))
    created_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    connection.execute(
        """INSERT INTO job_queue(
            id, project_id, environment_id, run_id, task_id, batch_id,
            status, payload_ciphertext, created_at
        ) VALUES(?, ?, ?, ?, ?, ?, 'queued', ?, ?)""",
        (job_id, project_id, environment_id, run_id, task_id, batch_id, ciphertext, created_at),
    )
    return job_id


def claim_next_job(
    connection,
    worker_id: str,
    *,
    max_per_env: int | None = None,
    lease_seconds: int | None = None,
) -> dict[str, Any] | None:
    """Atomically claim the oldest eligible queued job respecting per-environment concurrency."""
    limit_per_env = max_per_env if max_per_env is not None else rt.SETTINGS.max_concurrent_runs_per_env
    skip_locked = " FOR UPDATE SKIP LOCKED" if getattr(connection, "is_postgres", False) else ""
    connection.execute("BEGIN IMMEDIATE")
    candidates = connection.execute(
        f"""SELECT * FROM job_queue
        WHERE status='queued'
        ORDER BY created_at ASC, id ASC
        LIMIT 25{skip_locked}"""
    ).fetchall()
    for row in candidates:
        active_in_env = connection.execute(
            "SELECT COUNT(*) FROM job_queue WHERE environment_id=? AND status='running'",
            (row["environment_id"],),
        ).fetchone()[0]
        if active_in_env >= limit_per_env:
            continue
        ts = rt.now()
        deadline = _lease_deadline(lease_seconds)
        updated = connection.execute(
            """UPDATE job_queue
            SET status='running', worker_id=?, lease_expires_at=?, started_at=?
            WHERE id=? AND status='queued'""",
            (worker_id, deadline, ts, row["id"]),
        )
        if updated.rowcount != 1:
            continue
        payload = json.loads(decrypt_secret(row["payload_ciphertext"])) if row["payload_ciphertext"] else {}
        return {
            "id": row["id"],
            "projectId": row["project_id"],
            "environmentId": row["environment_id"],
            "runId": row["run_id"],
            "taskId": row["task_id"],
            "batchId": row["batch_id"],
            "payload": payload,
        }
    return None


def renew_lease(connection, job_id: str, worker_id: str, *, lease_seconds: int | None = None) -> bool:
    deadline = _lease_deadline(lease_seconds)
    updated = connection.execute(
        "UPDATE job_queue SET lease_expires_at=? WHERE id=? AND worker_id=? AND status='running'",
        (deadline, job_id, worker_id),
    )
    return updated.rowcount == 1


def finish_job(connection, job_id: str, *, status: str = "done", error: str | None = None) -> None:
    """Mark job terminal and immediately scrub encrypted runtime secrets."""
    connection.execute(
        """UPDATE job_queue
        SET status=?, error=?, finished_at=?, payload_ciphertext=NULL, lease_expires_at=NULL
        WHERE id=?""",
        (status, error, rt.now(), job_id),
    )


def cancel_queued_run(connection, run_id: str, project_id: str) -> dict[str, Any]:
    """Cancel a queued run before any worker claims it. Running jobs are never blindly killed/replayed."""
    connection.execute("BEGIN IMMEDIATE")
    run = connection.execute(
        "SELECT id, status FROM runs WHERE id=? AND project_id=?",
        (run_id, project_id),
    ).fetchone()
    if not run:
        raise HTTPException(404, "执行记录不存在")
    job = connection.execute(
        f"SELECT * FROM job_queue WHERE run_id=? AND project_id=?{getattr(connection, 'for_update', '')}",
        (run_id, project_id),
    ).fetchone()
    if job and job["status"] != "queued":
        raise HTTPException(409, "任务已开始执行或已结束，无法取消排队")
    if not job and run["status"] != "queued":
        raise HTTPException(409, "任务已开始执行或已结束，无法取消排队")
    ts = rt.now()
    if job:
        connection.execute(
            """UPDATE job_queue
            SET status='cancelled', error='已取消排队，未发送测试请求', finished_at=?, payload_ciphertext=NULL
            WHERE id=? AND status='queued'""",
            (ts, job["id"]),
        )
    connection.execute(
        """UPDATE runs
        SET status='error', error='已取消排队，未发送测试请求', finished_at=?, allure_status='unavailable'
        WHERE id=? AND status='queued'""",
        (ts, run_id),
    )
    if job and job["task_id"]:
        task_row = connection.execute("SELECT id, batch_id FROM agent_tasks WHERE id=?", (job["task_id"],)).fetchone()
        if task_row:
            if task_row["batch_id"]:
                connection.execute(
                    "UPDATE case_drafts SET status='draft', run_id=NULL, updated_at=? WHERE batch_id=? AND status='running'",
                    (ts, task_row["batch_id"]),
                )
            tasks.event(connection, task_row["id"], "cancelled", "已取消排队，未发送测试请求")
    return {"runId": run_id, "status": "cancelled"}


def recover_expired_leases(connection, *, now_iso: str | None = None) -> int:
    """Reconcile crashed external workers whose lease expired without replaying HTTP writes."""
    cutoff = now_iso or rt.now()
    connection.execute("BEGIN IMMEDIATE")
    expired = connection.execute(
        """SELECT * FROM job_queue
        WHERE status='running' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?""",
        (cutoff,),
    ).fetchall()
    count = 0
    for job in expired:
        message = "执行 Worker 租约超时中断，结果未知。请核对原运行及业务数据，未自动重试。"
        connection.execute(
            """UPDATE job_queue
            SET status='interrupted', error=?, finished_at=?, payload_ciphertext=NULL, lease_expires_at=NULL
            WHERE id=? AND status='running'""",
            (message, cutoff, job["id"]),
        )
        connection.execute(
            """UPDATE runs
            SET status='error', error=?, finished_at=?, allure_status='unavailable'
            WHERE id=? AND status IN ('queued', 'running')""",
            (message, cutoff, job["run_id"]),
        )
        if job["batch_id"]:
            connection.execute(
                """UPDATE case_drafts
                SET status='interrupted', failure_reason=?, updated_at=?
                WHERE batch_id=? AND status='running'""",
                ("执行 Worker 中断，请核对原报告", cutoff, job["batch_id"]),
            )
        if job["task_id"]:
            tasks.event(connection, job["task_id"], "interrupted", message)
        count += 1
    return count


def queue_status(connection, project_id: str) -> dict[str, Any]:
    rows = connection.execute(
        """SELECT id, environment_id, run_id, task_id, status, worker_id, created_at, started_at, finished_at
        FROM job_queue WHERE project_id=?
        ORDER BY created_at DESC, id DESC LIMIT 50""",
        (project_id,),
    ).fetchall()
    counts = {"queued": 0, "running": 0}
    for row in rows:
        if row["status"] in counts:
            counts[row["status"]] += 1
    return {
        "workerMode": worker_mode(),
        "maxConcurrentRuns": rt.SETTINGS.max_concurrent_runs,
        "maxConcurrentRunsPerEnv": rt.SETTINGS.max_concurrent_runs_per_env,
        "queuedCount": counts["queued"],
        "runningCount": counts["running"],
        "items": [
            {
                "id": row["id"],
                "environmentId": row["environment_id"],
                "runId": row["run_id"],
                "taskId": row["task_id"],
                "status": row["status"],
                "workerId": row["worker_id"],
                "createdAt": row["created_at"],
                "startedAt": row["started_at"],
                "finishedAt": row["finished_at"],
            }
            for row in rows
        ],
    }

"""Standalone bounded execution worker consuming durable jobs from job_queue."""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor

from .runtime import rt
from .services.queue import claim_next_job, finish_job, recover_expired_leases, renew_lease

logging.basicConfig(level=logging.INFO, format="%(asctime)s [worker] %(levelname)s %(message)s")
logger = logging.getLogger("interface_test.worker")


def _run_job(job: dict, worker_id: str, stop_event: threading.Event) -> None:
    job_id = job["id"]
    run_id = job["runId"]
    task_id = job.get("taskId")
    batch_id = job.get("batchId")
    payload = job.get("payload") or {}
    env_payload = payload.get("env_payload") or {}
    cases = payload.get("cases") or []
    raw_login = payload.get("login")
    login = tuple(raw_login) if isinstance(raw_login, list) and len(raw_login) == 3 else None

    heartbeat_stop = threading.Event()
    interval = max(10.0, rt.SETTINGS.worker_lease_seconds / 3.0)

    def _heartbeat() -> None:
        while not heartbeat_stop.wait(interval):
            if stop_event.is_set():
                return
            try:
                with rt.db() as conn:
                    renew_lease(conn, job_id, worker_id)
            except Exception:
                logger.exception("Failed to renew lease for job %s", job_id)

    hb_thread = threading.Thread(target=_heartbeat, name=f"lease-{job_id[:8]}", daemon=True)
    hb_thread.start()
    try:
        logger.info("Executing job=%s run=%s task=%s env=%s", job_id, run_id, task_id or "-", job["environmentId"])
        if task_id:
            rt.execute_agent_task(task_id, run_id, env_payload, cases, login, batch_id)
        else:
            rt.run_pytest(run_id, env_payload, cases)
        with rt.db() as conn:
            finish_job(conn, job_id, status="done")
        logger.info("Completed job=%s run=%s", job_id, run_id)
    except Exception as exc:
        logger.exception("Job %s failed with unhandled error", job_id)
        with rt.db() as conn:
            finish_job(conn, job_id, status="failed", error=str(exc)[:500])
    finally:
        heartbeat_stop.set()
        hb_thread.join(timeout=2)


def process_one_job(worker_id: str = "test-worker") -> bool:
    """Claim and execute a single queued job synchronously (useful for tests & one-shot runners)."""
    with rt.db() as conn:
        job = claim_next_job(conn, worker_id)
    if not job:
        return False
    _run_job(job, worker_id, threading.Event())
    return True


def run_worker_loop() -> None:
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    max_workers = rt.SETTINGS.max_concurrent_runs
    poll_interval = float(os.environ.get("WORKER_POLL_INTERVAL", "1.0"))
    stop_event = threading.Event()

    def _handle_signal(signum, _frame):
        logger.info("Received signal %s, draining active runs...", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info(
        "Starting worker=%s max_concurrent=%d per_env=%d lease=%ds",
        worker_id,
        max_workers,
        rt.SETTINGS.max_concurrent_runs_per_env,
        rt.SETTINGS.worker_lease_seconds,
    )

    last_recovery = 0.0
    in_flight: set[Future] = set()
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="run-exec") as pool:
        while not stop_event.is_set():
            in_flight = {f for f in in_flight if not f.done()}
            now_mono = time.monotonic()
            if now_mono - last_recovery >= 30.0:
                last_recovery = now_mono
                try:
                    with rt.db() as conn:
                        recovered = recover_expired_leases(conn)
                    if recovered:
                        logger.warning("Recovered %d expired worker leases", recovered)
                except Exception:
                    logger.exception("Lease recovery check failed")

            claimed = False
            while len(in_flight) < max_workers and not stop_event.is_set():
                try:
                    with rt.db() as conn:
                        job = claim_next_job(conn, worker_id)
                except Exception:
                    logger.exception("Failed to claim next job")
                    break
                if not job:
                    break
                claimed = True
                in_flight.add(pool.submit(_run_job, job, worker_id, stop_event))

            if not claimed:
                stop_event.wait(poll_interval)

    logger.info("Worker %s exited cleanly.", worker_id)


if __name__ == "__main__":
    run_worker_loop()

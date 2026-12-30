"""RQ worker entrypoint and job execution.

Run with:  python -m app.worker
Each RQ job calls process_job(job_id, request_id). The worker claims the DB job
with a conditional update, simulates generation while sending heartbeats, and
either captures credits once (success) or requeues / releases them (failure).
"""

from __future__ import annotations

import logging
import os
import random
import socket
import time
from typing import Any

from rq import Queue, Worker

from app.config import Settings, get_settings
from app.credits import (
    claim_job,
    complete_job_success,
    handle_job_failure,
    touch_heartbeat,
)
from app.db import get_worker_pool
from app.logging_config import configure_logging, job_id_var, request_id_var
from app.queueing import enqueue_job, redis_connection

logger = logging.getLogger("app.worker")


class LostOwnership(Exception):
    """Heartbeat failed because another worker took over the attempt."""


def _simulate_work(settings: Settings, job_id: str, attempt: int) -> None:
    """Sleep for the configured generation time while heartbeating."""
    duration = random.uniform(settings.work_min_seconds, settings.work_max_seconds)
    if duration <= 0:
        return
    interval = max(1.0, settings.heartbeat_interval_seconds)
    deadline = time.monotonic() + duration
    pool = get_worker_pool()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))
        if time.monotonic() >= deadline:
            break
        with pool.connection() as conn:
            if not touch_heartbeat(conn, job_id, attempt):
                raise LostOwnership(f"lost ownership of job {job_id} attempt {attempt}")


def process_job(job_id: str, request_id: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    job_id_var.set(str(job_id))
    request_id_var.set(request_id)
    pool = get_worker_pool()

    with pool.connection() as conn:
        job = claim_job(conn, str(job_id))
    if job is None:
        logger.info("job not claimable; skipping")
        return {"job_id": str(job_id), "status": "skipped"}

    attempt = int(job["attempt"])
    logger.info("job attempt started", extra={"attempt": attempt, "user_id": str(job["user_id"])})

    try:
        _simulate_work(settings, str(job_id), attempt)
        if random.random() < settings.fail_rate:
            raise RuntimeError("simulated generation failure (FAIL_RATE)")
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        logger.warning("job attempt failed", extra={"attempt": attempt, "error": error})
        with pool.connection() as conn:
            state, requeue = handle_job_failure(conn, str(job_id), attempt, error)
        if requeue:
            try:
                enqueue_job(
                    str(job_id),
                    attempt_number=attempt + 1,
                    request_id=request_id,
                    settings=settings,
                )
                logger.info("job requeued", extra={"attempt": attempt, "next_attempt": attempt + 1})
            except Exception:
                # The job is durably queued in Postgres; the reconciler will enqueue it.
                logger.exception("requeue enqueue failed; reconciler will recover")
        else:
            logger.info("job attempt ended", extra={"attempt": attempt, "final_status": state})
        return {"job_id": str(job_id), "status": state, "attempt": attempt}

    with pool.connection() as conn:
        ok = complete_job_success(conn, str(job_id), attempt)
    if ok:
        logger.info("job succeeded", extra={"attempt": attempt})
    return {"job_id": str(job_id), "status": "succeeded" if ok else "stale", "attempt": attempt}


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    # Do not open the DB pool here: RQ forks a child per job on Linux, and
    # connections must be created lazily inside that child (see get_worker_pool()).
    connection = redis_connection(settings)
    queue = Queue(settings.queue_name, connection=connection)
    worker = Worker(
        [queue],
        connection=connection,
        name=f"{socket.gethostname()}-{os.getpid()}",
        worker_ttl=90,
    )
    logger.info("worker started", extra={"queue": settings.queue_name})
    # RQ installs its own SIGTERM/SIGINT handlers for graceful warm shutdown.
    worker.work(with_scheduler=False, logging_level="WARNING")
    logger.info("worker stopped")


if __name__ == "__main__":
    main()

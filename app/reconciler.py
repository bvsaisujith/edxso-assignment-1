"""Reconciler loop: keeps Postgres and Redis consistent.

Every RECONCILE_INTERVAL_SECONDS it:
  1. Re-enqueues queued jobs whose RQ task is missing from Redis.
  2. Recovers running jobs with no heartbeat for STALE_RUNNING_SECONDS by
     re-queueing them (or failing + releasing credits when attempts are spent).
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from typing import Any

import redis
from psycopg_pool import ConnectionPool
from rq.exceptions import NoSuchJobError
from rq.job import Job

from app.config import Settings, get_settings
from app.credits import recover_stale_job
from app.db import get_worker_pool
from app.logging_config import configure_logging
from app.queueing import enqueue_job, redis_connection, rq_job_id

logger = logging.getLogger("app.reconciler")

_PRESENT_IN_RQ = {"queued", "deferred", "scheduled", "ready_to_enqueue"}


def _rq_status(rq_job: Job) -> str:
    status = rq_job.get_status(refresh=True)
    return getattr(status, "value", status)


def reconcile_once(
    settings: Settings | None = None,
    *,
    pool: ConnectionPool | None = None,
    redis_conn: redis.Redis | None = None,
) -> dict[str, int]:
    settings = settings or get_settings()
    pool = pool or get_worker_pool()
    rconn = redis_conn or redis_connection(settings)
    result = {"queued_reenqueued": 0, "stale_requeued": 0, "stale_failed": 0}

    # 1) Queued in Postgres but missing from Redis.
    with pool.connection() as conn:
        with conn.transaction():
            rows = conn.execute(
                """
                SELECT id, attempt, request_id
                  FROM jobs
                 WHERE status = 'queued'
                   AND updated_at < now() - make_interval(secs => %s)
                 ORDER BY created_at
                 LIMIT 100
                """,
                (settings.queued_grace_seconds,),
            ).fetchall()

    for row in rows:
        job_id = str(row["id"])
        next_attempt = int(row["attempt"]) + 1
        rq_id = rq_job_id(job_id, next_attempt)
        rq_job: Job | None = None
        status: str | None = None
        try:
            rq_job = Job.fetch(rq_id, connection=rconn)
            status = _rq_status(rq_job)
        except NoSuchJobError:
            rq_job = None

        if status in _PRESENT_IN_RQ:
            continue
        if rq_job is not None:
            # Orphaned RQ task (started/failed/finished) for a job that Postgres
            # says is still queued: remove it so the next attempt can run.
            try:
                rq_job.delete(remove_from_queue=True)
            except Exception:
                logger.warning("could not delete orphan RQ job", extra={"rq_job_id": rq_id})
        try:
            enqueue_job(
                job_id,
                attempt_number=next_attempt,
                request_id=row["request_id"],
                settings=settings,
                connection=rconn,
            )
            result["queued_reenqueued"] += 1
            logger.warning(
                "re-enqueued queued job missing from redis",
                extra={"job_id": job_id, "attempt": next_attempt},
            )
        except Exception:
            logger.exception("re-enqueue failed", extra={"job_id": job_id})

    # 2) Running jobs with a stale heartbeat.
    with pool.connection() as conn:
        with conn.transaction():
            stale_rows = conn.execute(
                """
                SELECT id, attempt, request_id
                  FROM jobs
                 WHERE status = 'running'
                   AND (heartbeat_at IS NULL
                        OR heartbeat_at < now() - make_interval(secs => %s))
                 ORDER BY heartbeat_at NULLS FIRST
                 LIMIT 100
                """,
                (settings.stale_running_seconds,),
            ).fetchall()

    for row in stale_rows:
        job_id = str(row["id"])
        with pool.connection() as conn:
            state, requeue = recover_stale_job(
                conn, job_id, settings.stale_running_seconds
            )
        if state == "failed":
            result["stale_failed"] += 1
            logger.warning(
                "stale job failed after max attempts", extra={"job_id": job_id}
            )
        elif requeue:
            try:
                enqueue_job(
                    job_id,
                    attempt_number=int(row["attempt"]) + 1,
                    request_id=row["request_id"],
                    settings=settings,
                    connection=rconn,
                )
                result["stale_requeued"] += 1
                logger.warning(
                    "recovered stale running job",
                    extra={"job_id": job_id, "next_attempt": int(row["attempt"]) + 1},
                )
            except Exception:
                # Postgres already says queued; next loop re-enqueues it.
                logger.exception("recovery enqueue failed", extra={"job_id": job_id})

    if any(result.values()):
        logger.info("reconcile pass complete", extra=result)
    return result


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = threading.Event()

    def _stop(_signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info(
        "reconciler started",
        extra={
            "interval_seconds": settings.reconcile_interval_seconds,
            "stale_running_seconds": settings.stale_running_seconds,
        },
    )
    connection = redis_connection(settings)
    heartbeat_ttl = max(30, settings.reconcile_interval_seconds * 3)
    while not stop.is_set():
        try:
            reconcile_once(settings, redis_conn=connection)
        except Exception:
            logger.exception("reconcile pass failed")
        try:
            # Health signal for the container healthcheck and exporter.
            connection.set("reconciler:heartbeat", str(time.time()), ex=heartbeat_ttl)
        except Exception:
            logger.exception("could not write reconciler heartbeat")
        stop.wait(settings.reconcile_interval_seconds)
    logger.info("reconciler stopped")


if __name__ == "__main__":
    main()

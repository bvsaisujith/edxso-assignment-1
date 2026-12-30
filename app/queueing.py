"""Redis/RQ helpers shared by the API, worker and reconciler."""

from __future__ import annotations

import logging

import redis
from rq import Queue

from app.config import Settings, get_settings

logger = logging.getLogger("app.queue")


def rq_job_id(job_id: str, attempt_number: int) -> str:
    """One RQ job id per attempt, so a retry never collides with the attempt that
    is still finishing. attempt_number is the 1-based attempt about to run."""
    return f"{job_id}-a{attempt_number}"


def redis_connection(settings: Settings | None = None) -> redis.Redis:
    settings = settings or get_settings()
    return redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=5)


def get_queue(settings: Settings | None = None, connection: redis.Redis | None = None) -> Queue:
    settings = settings or get_settings()
    return Queue(settings.queue_name, connection=connection or redis_connection(settings))


def enqueue_job(
    job_id: str,
    *,
    attempt_number: int,
    request_id: str | None = None,
    settings: Settings | None = None,
    connection: redis.Redis | None = None,
) -> str:
    settings = settings or get_settings()
    queue = get_queue(settings, connection)
    rq_id = rq_job_id(job_id, attempt_number)
    queue.enqueue_call(
        func="app.worker.process_job",
        kwargs={"job_id": str(job_id), "request_id": request_id},
        job_id=rq_id,
        timeout=int(settings.work_max_seconds) + 120,
        result_ttl=0,
        failure_ttl=0,
    )
    return rq_id


def check_redis(settings: Settings | None = None) -> bool:
    try:
        return bool(redis_connection(settings).ping())
    except Exception:  # pragma: no cover - exercised by readiness failure
        logger.exception("redis readiness check failed")
        return False

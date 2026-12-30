#!/usr/bin/env python3
"""Small Prometheus exporter for queue, job and worker state.

Reads RQ/Redis (queue length, live workers, reconciler heartbeat) and Postgres
(queued/running counts, oldest queued job age, job outcomes) on every scrape.
Serves /metrics on :9100 for Prometheus.
"""

from __future__ import annotations

import logging
import os
import sys
import time

import psycopg
import redis
from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.core import GaugeMetricFamily
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from rq import Queue, Worker

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format='{"level":"%(levelname)s","logger":"exporter","message":"%(message)s"}',
    stream=sys.stdout,
)
logger = logging.getLogger("exporter")


def _database_url() -> str:
    """Connect as the read-only exporter role (EXPORTER_DATABASE_URL).

    Falls back to DATABASE_URL for deployments that have not set the role yet,
    and injects EXPORTER_DB_PASSWORD when the URL has no password.
    """
    url = os.environ.get("EXPORTER_DATABASE_URL") or os.environ["DATABASE_URL"]
    params = conninfo_to_dict(url)
    password = os.environ.get("EXPORTER_DB_PASSWORD", "")
    if not params.get("password") and password:
        params["password"] = password
    return make_conninfo(**params)


DATABASE_URL = _database_url()
REDIS_URL = os.environ["REDIS_URL"]
QUEUE_NAME = os.environ.get("QUEUE_NAME", "jobs")
STALE_SECONDS = int(os.environ.get("STALE_RUNNING_SECONDS", "180"))
PORT = int(os.environ.get("EXPORTER_PORT", "9100"))

_JOBS_SQL = """
SELECT
    count(*) FILTER (WHERE status = 'queued') AS queued,
    count(*) FILTER (WHERE status = 'running') AS running,
    count(*) FILTER (WHERE status = 'running'
                       AND (heartbeat_at IS NULL
                            OR heartbeat_at < now() - make_interval(secs => %s))) AS stale_running,
    count(*) FILTER (WHERE status = 'failed'
                       AND finished_at > now() - interval '5 minutes') AS failed_5m,
    count(*) FILTER (WHERE status IN ('succeeded', 'failed')
                       AND finished_at > now() - interval '5 minutes') AS finished_5m,
    count(*) FILTER (WHERE status = 'failed') AS failed_all_time,
    count(*) FILTER (WHERE status = 'succeeded') AS succeeded_all_time,
    EXTRACT(EPOCH FROM now() - min(created_at) FILTER (WHERE status = 'queued')) AS oldest_age
FROM jobs
"""


class EdxsoCollector:
    def collect(self):
        # ---- Postgres-backed metrics ----------------------------------------
        db_up = 0.0
        db: dict = {}
        try:
            with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
                row = conn.execute(_JOBS_SQL, (STALE_SECONDS,)).fetchone()
            if row is not None:
                db = {
                    "queued": row[0],
                    "running": row[1],
                    "stale_running": row[2],
                    "failed_5m": row[3],
                    "finished_5m": row[4],
                    "failed_all_time": row[5],
                    "succeeded_all_time": row[6],
                    "oldest_age": row[7],
                }
                db_up = 1.0
        except Exception as exc:  # keep serving other metrics when DB is down
            logger.warning("db scrape failed: %s", exc)

        yield GaugeMetricFamily("edxso_db_up", "1 if the exporter can query Postgres", db_up)
        yield GaugeMetricFamily("edxso_queued_jobs", "Jobs currently queued in Postgres", db.get("queued", 0))
        yield GaugeMetricFamily("edxso_running_jobs", "Jobs currently marked running", db.get("running", 0))
        yield GaugeMetricFamily(
            "edxso_stale_running_jobs",
            f"Running jobs with a heartbeat older than {STALE_SECONDS}s",
            db.get("stale_running", 0),
        )
        yield GaugeMetricFamily("edxso_jobs_failed_5m", "Jobs that finished failed in the last 5 minutes", db.get("failed_5m", 0))
        yield GaugeMetricFamily("edxso_jobs_finished_5m", "Jobs that finished (succeeded or failed) in the last 5 minutes", db.get("finished_5m", 0))
        yield GaugeMetricFamily("edxso_jobs_failed_all_time", "Failed jobs (all time)", db.get("failed_all_time", 0))
        yield GaugeMetricFamily("edxso_jobs_succeeded_all_time", "Succeeded jobs (all time)", db.get("succeeded_all_time", 0))
        oldest = float(db["oldest_age"]) if db.get("oldest_age") is not None else 0.0
        yield GaugeMetricFamily("edxso_oldest_queued_job_age_seconds", "Age of the oldest queued job in seconds (0 if none)", oldest)

        # ---- Redis / RQ-backed metrics --------------------------------------
        redis_up = 0.0
        queue_length = 0
        live_workers = 0
        reconciler_nan = float("nan")
        try:
            conn = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
            conn.ping()
            redis_up = 1.0
            queue_length = int(Queue(QUEUE_NAME, connection=conn).count)
            live_workers = len(Worker.all(connection=conn))
            hb = conn.get("reconciler:heartbeat")
            if hb is not None:
                reconciler_nan = max(0.0, time.time() - float(hb))
        except Exception as exc:
            logger.warning("redis scrape failed: %s", exc)

        yield GaugeMetricFamily("edxso_redis_up", "1 if the exporter can query Redis", redis_up)
        yield GaugeMetricFamily("edxso_queue_length_rq", "Tasks waiting in the RQ queue", queue_length)
        yield GaugeMetricFamily("edxso_live_workers", "RQ workers currently registered", live_workers)
        yield GaugeMetricFamily(
            "edxso_reconciler_heartbeat_age_seconds",
            "Seconds since the reconciler last wrote its heartbeat (NaN if missing)",
            reconciler_nan,
        )


def main() -> None:
    registry = CollectorRegistry()
    registry.register(EdxsoCollector())
    start_http_server(PORT, addr="0.0.0.0", registry=registry)
    logger.info("exporter listening on :%d", PORT)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()

"""Reconciler tests: missing queue entries and stale worker heartbeats."""

from __future__ import annotations

import pytest
from rq.job import Job

from app.credits import claim_job
from app.db import get_worker_pool
from app.queueing import redis_connection, rq_job_id
from app.reconciler import reconcile_once
from app.worker import process_job
from tests.conftest import create_job, job_row, ledger_rows, wallet_for

pytestmark = pytest.mark.integration


def _rq_status(settings, rq_id: str) -> str | None:
    try:
        job = Job.fetch(rq_id, connection=redis_connection(settings))
    except Exception:
        return None
    status = job.get_status(refresh=True)
    return getattr(status, "value", status)


def test_queued_job_present_in_redis_is_not_duplicated(client, register_user, settings):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]
    # Old enough to pass the grace period, but still queued in Redis.
    with get_worker_pool().connection() as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE jobs SET updated_at = now() - interval '1 hour' WHERE id = %s",
                (job_id,),
            )
    result = reconcile_once(settings)
    assert result == {"queued_reenqueued": 0, "stale_requeued": 0, "stale_failed": 0}
    assert _rq_status(settings, rq_job_id(job_id, 1)) == "queued"


def test_queued_job_missing_from_redis_is_reenqueued(client, register_user, settings):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]

    # Simulate Redis losing the task after the API committed the job.
    rq_job = Job.fetch(rq_job_id(job_id, 1), connection=redis_connection(settings))
    rq_job.delete()
    with get_worker_pool().connection() as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE jobs SET updated_at = now() - interval '1 hour' WHERE id = %s",
                (job_id,),
            )

    result = reconcile_once(settings)
    assert result["queued_reenqueued"] == 1
    assert _rq_status(settings, rq_job_id(job_id, 1)) == "queued"

    # The re-enqueued task is claimable and completes normally.
    assert process_job(job_id)["status"] == "succeeded"
    assert wallet_for(user["user"]["id"]) == {"balance": 90, "reserved": 0, "available": 90}


def test_killed_workers_job_is_recovered(client, register_user, settings):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]

    # Simulate a worker that claimed the job and then died (no heartbeat).
    with get_worker_pool().connection() as conn:
        claimed = claim_job(conn, job_id)
        assert claimed["attempt"] == 1
        with conn.transaction():
            conn.execute(
                "UPDATE jobs SET heartbeat_at = now() - interval '10 minutes' WHERE id = %s",
                (job_id,),
            )
    assert job_row(job_id)["status"] == "running"
    assert wallet_for(user["user"]["id"]) == {"balance": 100, "reserved": 10, "available": 90}

    result = reconcile_once(settings)
    assert result["stale_requeued"] == 1
    row = job_row(job_id)
    assert row["status"] == "queued"
    assert row["attempt"] == 1
    assert "recovered" in row["error"]
    assert _rq_status(settings, rq_job_id(job_id, 2)) == "queued"

    # A live worker picks up attempt 2.
    outcome = process_job(job_id)
    assert outcome["status"] == "succeeded"
    assert outcome["attempt"] == 2
    final = job_row(job_id)
    assert final["status"] == "succeeded"
    assert final["attempt"] == 2
    assert wallet_for(user["user"]["id"]) == {"balance": 90, "reserved": 0, "available": 90}
    assert ledger_rows(job_id) == [
        {"type": "reserve", "amount": 10},
        {"type": "capture", "amount": 10},
    ]


def test_running_job_with_fresh_heartbeat_is_left_alone(client, register_user, settings):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]
    with get_worker_pool().connection() as conn:
        claim_job(conn, job_id)
    result = reconcile_once(settings)
    assert result == {"queued_reenqueued": 0, "stale_requeued": 0, "stale_failed": 0}
    assert job_row(job_id)["status"] == "running"
    assert wallet_for(user["user"]["id"])["reserved"] == 10


def test_stale_job_with_no_attempts_left_fails_and_releases(client, register_user, settings, monkeypatch):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]
    with get_worker_pool().connection() as conn:
        claim_job(conn, job_id)
        with conn.transaction():
            conn.execute(
                "UPDATE jobs SET attempt = max_attempts, heartbeat_at = now() - interval '10 minutes' "
                "WHERE id = %s",
                (job_id,),
            )

    result = reconcile_once(settings)
    assert result["stale_failed"] == 1
    assert result["stale_requeued"] == 0
    row = job_row(job_id)
    assert row["status"] == "failed"
    assert row["attempt"] == 3
    assert wallet_for(user["user"]["id"]) == {"balance": 100, "reserved": 0, "available": 100}
    assert ledger_rows(job_id) == [
        {"type": "reserve", "amount": 10},
        {"type": "release", "amount": 10},
    ]

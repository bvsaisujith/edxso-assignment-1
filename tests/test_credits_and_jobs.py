"""Task 1 acceptance tests: idempotency, safe credits, failures, ownership."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from rq.job import Job

from app.credits import claim_job
from app.db import get_admin_pool, get_worker_pool
from app.queueing import redis_connection, rq_job_id
from app.worker import process_job
from tests.conftest import create_job, job_row, ledger_rows, wallet_for

pytestmark = pytest.mark.integration


def test_same_idempotency_key_gives_one_job_and_one_charge(client, register_user, settings):
    user = register_user()
    key = str(uuid4())

    first = client.post(
        "/api/generate", headers={**user["headers"], "Idempotency-Key": key}, json={}
    )
    assert first.status_code == 202
    assert first.json()["created"] is True
    assert first.headers["Idempotent-Replayed"] == "false"
    job_id = first.json()["job_id"]

    second = client.post(
        "/api/generate", headers={**user["headers"], "Idempotency-Key": key}, json={}
    )
    assert second.status_code == 202
    assert second.json() == {"job_id": job_id, "status": "queued", "created": False}
    assert second.headers["Idempotent-Replayed"] == "true"

    # One reservation, not two.
    assert wallet_for(user["user"]["id"]) == {"balance": 100, "reserved": 10, "available": 90}
    assert ledger_rows(job_id) == [{"type": "reserve", "amount": 10}]

    result = process_job(job_id, request_id="test-request")
    assert result["status"] == "succeeded"

    # Exactly one capture and one deduction.
    assert wallet_for(user["user"]["id"]) == {"balance": 90, "reserved": 0, "available": 90}
    assert ledger_rows(job_id) == [
        {"type": "reserve", "amount": 10},
        {"type": "capture", "amount": 10},
    ]

    # Replaying after success still returns the same job and charges nothing.
    third = client.post(
        "/api/generate", headers={**user["headers"], "Idempotency-Key": key}, json={}
    )
    assert third.status_code == 202
    assert third.json() == {"job_id": job_id, "status": "succeeded", "created": False}
    assert wallet_for(user["user"]["id"])["balance"] == 90
    assert len(ledger_rows(job_id)) == 2
    fetched = client.get(f"/api/jobs/{job_id}", headers=user["headers"])
    assert fetched.json()["status"] == "succeeded"


def test_idempotency_keys_are_scoped_per_user(client, register_user):
    alice = register_user()
    bob = register_user()
    key = "shared-key"

    a = create_job(client, alice["headers"], key)
    b = create_job(client, bob["headers"], key)
    assert a["job_id"] != b["job_id"]
    assert a["created"] is True and b["created"] is True
    assert wallet_for(alice["user"]["id"])["reserved"] == 10
    assert wallet_for(bob["user"]["id"])["reserved"] == 10


def test_parallel_requests_cannot_overspend(client, register_user):
    user = register_user()

    def attempt(i: int) -> int:
        response = client.post(
            "/api/generate",
            headers={**user["headers"], "Idempotency-Key": f"parallel-{i}"},
            json={},
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=12) as pool:
        codes = list(pool.map(attempt, range(12)))

    assert codes.count(202) == 10, codes
    assert codes.count(402) == 2, codes
    wallet = wallet_for(user["user"]["id"])
    assert wallet == {"balance": 100, "reserved": 100, "available": 0}
    with get_admin_pool().connection() as conn:
        with conn.transaction():
            count = conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"]
            reserves = conn.execute(
                "SELECT count(*) AS n FROM credit_ledger WHERE type = 'reserve'"
            ).fetchone()["n"]
    assert count == 10
    assert reserves == 10


def test_failed_job_retries_three_times_then_costs_nothing(client, register_user, monkeypatch, settings):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]
    monkeypatch.setattr(settings, "fail_rate", 1.0)

    first = process_job(job_id, request_id="req-fail")
    assert first["status"] == "queued"
    assert job_row(job_id)["status"] == "queued"
    assert job_row(job_id)["attempt"] == 1
    assert wallet_for(user["user"]["id"])["reserved"] == 10

    # The worker enqueued the next attempt in Redis.
    next_job = Job.fetch(rq_job_id(job_id, 2), connection=redis_connection(settings))
    assert next_job.get_status() == "queued"

    second = process_job(job_id, request_id="req-fail")
    assert second["status"] == "queued"
    assert job_row(job_id)["attempt"] == 2
    assert wallet_for(user["user"]["id"])["reserved"] == 10

    third = process_job(job_id, request_id="req-fail")
    assert third["status"] == "failed"
    row = job_row(job_id)
    assert row["status"] == "failed"
    assert row["attempt"] == 3
    assert "simulated generation failure" in row["error"]
    assert row["finished_at"] is not None

    # Failed job costs nothing: reservation released, balance untouched.
    assert wallet_for(user["user"]["id"]) == {"balance": 100, "reserved": 0, "available": 100}
    assert ledger_rows(job_id) == [
        {"type": "reserve", "amount": 10},
        {"type": "release", "amount": 10},
    ]

    # A late duplicate execution of the dead attempt is a no-op.
    assert process_job(job_id)["status"] == "skipped"
    assert wallet_for(user["user"]["id"])["balance"] == 100
    assert len(ledger_rows(job_id)) == 2


def test_retry_then_success_captures_once(client, register_user, monkeypatch, settings):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]

    monkeypatch.setattr(settings, "fail_rate", 1.0)
    assert process_job(job_id)["status"] == "queued"
    assert job_row(job_id)["status"] == "queued"

    monkeypatch.setattr(settings, "fail_rate", 0.0)
    assert process_job(job_id)["status"] == "succeeded"
    row = job_row(job_id)
    assert row["status"] == "succeeded"
    assert row["attempt"] == 2
    assert row["error"] is None
    assert wallet_for(user["user"]["id"]) == {"balance": 90, "reserved": 0, "available": 90}
    assert ledger_rows(job_id) == [
        {"type": "reserve", "amount": 10},
        {"type": "capture", "amount": 10},
    ]


def test_stale_attempt_cannot_capture_twice(client, register_user):
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]

    with get_worker_pool().connection() as conn:
        claimed = claim_job(conn, job_id)
    assert claimed["attempt"] == 1

    # A second worker cannot claim a running job.
    with get_worker_pool().connection() as conn:
        assert claim_job(conn, job_id) is None

    # Simulate another worker taking over as attempt 2 after recovery.
    with get_worker_pool().connection() as conn:
        with conn.transaction():
            conn.execute("UPDATE jobs SET status = 'queued' WHERE id = %s", (job_id,))
        claimed2 = claim_job(conn, job_id)
    assert claimed2["attempt"] == 2

    from app.credits import complete_job_success

    with get_worker_pool().connection() as conn:
        assert complete_job_success(conn, job_id, 2) is True
    with get_worker_pool().connection() as conn:
        # Late completion of attempt 1 is ignored, even though the job succeeded.
        assert complete_job_success(conn, job_id, 1) is False
    assert wallet_for(user["user"]["id"]) == {"balance": 90, "reserved": 0, "available": 90}
    assert ledger_rows(job_id) == [
        {"type": "reserve", "amount": 10},
        {"type": "capture", "amount": 10},
    ]


def test_insufficient_credits_is_rejected_without_side_effects(client, register_user):
    user = register_user()
    job_ids = [create_job(client, user["headers"])["job_id"] for _ in range(10)]
    assert len(set(job_ids)) == 10

    response = client.post(
        "/api/generate",
        headers={**user["headers"], "Idempotency-Key": "one-too-many"},
        json={},
    )
    assert response.status_code == 402
    assert "Insufficient credits" in response.json()["detail"]
    assert wallet_for(user["user"]["id"]) == {"balance": 100, "reserved": 100, "available": 0}

    # Completing all ten jobs spends exactly the balance.
    for job_id in job_ids:
        assert process_job(job_id)["status"] == "succeeded"
    assert wallet_for(user["user"]["id"]) == {"balance": 0, "reserved": 0, "available": 0}

    with get_admin_pool().connection() as conn:
        with conn.transaction():
            jobs = conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"]
            reserves = conn.execute(
                "SELECT count(*) AS n FROM credit_ledger WHERE type = 'reserve'"
            ).fetchone()["n"]
    assert jobs == 10 and reserves == 10


def test_generate_requires_non_blank_idempotency_key(client, register_user):
    user = register_user()
    missing = client.post("/api/generate", headers=user["headers"], json={})
    assert missing.status_code == 422
    blank = client.post(
        "/api/generate", headers={**user["headers"], "Idempotency-Key": "   "}, json={}
    )
    assert blank.status_code == 422
    with get_admin_pool().connection() as conn:
        with conn.transaction():
            assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
    assert wallet_for(user["user"]["id"])["reserved"] == 0


def test_owner_or_admin_can_read_job_others_get_404(client, register_user):
    alice = register_user()
    bob = register_user()
    admin = register_user(email="admin@example.com")

    with get_admin_pool().connection() as conn:
        with conn.transaction():
            conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (admin["user"]["id"],))

    job_id = create_job(client, alice["headers"])["job_id"]

    assert client.get(f"/api/jobs/{job_id}", headers=alice["headers"]).status_code == 200
    # Bob gets the same 404 as for a non-existent job: no existence oracle.
    bob_response = client.get(f"/api/jobs/{job_id}", headers=bob["headers"])
    assert bob_response.status_code == 404
    random_response = client.get(f"/api/jobs/{uuid4()}", headers=bob["headers"])
    assert random_response.status_code == 404
    assert bob_response.json() == random_response.json()

    # The admin token was issued with role=user; authorization uses the DB role.
    admin_response = client.get(f"/api/jobs/{job_id}", headers=admin["headers"])
    assert admin_response.status_code == 200
    assert admin_response.json()["id"] == job_id

    # Listing only returns the caller's own jobs.
    assert client.get("/api/jobs", headers=bob["headers"]).json() == {"items": []}
    assert len(client.get("/api/jobs", headers=alice["headers"]).json()["items"]) == 1


def test_job_listing_and_request_id_propagation(client, register_user):
    user = register_user()
    response = client.post(
        "/api/generate",
        headers={
            **user["headers"],
            "Idempotency-Key": "trace-me",
            "X-Request-ID": "trace-request-123",
        },
        json={},
    )
    assert response.status_code == 202
    assert response.headers["X-Request-ID"] == "trace-request-123"
    job_id = response.json()["job_id"]
    assert job_row(job_id)["request_id"] == "trace-request-123"

    fetched = client.get(f"/api/jobs/{job_id}", headers=user["headers"]).json()
    assert fetched["request_id"] == "trace-request-123"

    # Unsafe client-supplied request ids are replaced.
    weird = client.get("/healthz", headers={"X-Request-ID": "bad id with spaces"})
    assert weird.status_code == 200
    assert " " not in weird.headers["X-Request-ID"]

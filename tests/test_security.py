"""Task 6-7 security tests: RLS isolation, least-privilege roles, rate limits."""

from __future__ import annotations

import psycopg
import pytest
from psycopg import errors

from app.credits import claim_job
from app.db import get_pool, get_worker_pool, user_connection
from tests.conftest import EXPORTER_TEST_URL, create_job, wallet_for

pytestmark = pytest.mark.integration


# --------------------------------------------------------------------- RLS
def test_rls_hides_other_users_rows_even_without_app_filter(client, register_user):
    alice = register_user()
    bob = register_user()
    job_id = create_job(client, alice["headers"])["job_id"]

    # Bob's session cannot see or change Alice's rows, even with SQL that has
    # no user_id filter at all.
    with user_connection(bob["user"]["id"]) as conn:
        assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM credit_ledger").fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 1
        assert (
            conn.execute(
                "SELECT email FROM users"
            ).fetchone()["email"]
            == bob["email"]
        )
        cur = conn.execute("UPDATE jobs SET status = 'succeeded' WHERE id = %s", (job_id,))
        assert cur.rowcount == 0

    # Inserting a ledger row against a foreign job is rejected by the RLS
    # WITH CHECK policy (the job is invisible to Bob's session).
    with pytest.raises(errors.InsufficientPrivilege):
        with user_connection(bob["user"]["id"]) as conn:
            conn.execute(
                "INSERT INTO credit_ledger (job_id, type, amount) VALUES (%s, 'capture', 10)",
                (job_id,),
            )

    # Without app.user_id (for example a leaked connection or a missing
    # set_config call) every RLS table appears empty.
    with get_pool().connection() as conn:
        with conn.transaction():
            for table in ("users", "wallets", "jobs", "credit_ledger"):
                assert conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0

    # Alice still sees her own job and wallet.
    with user_connection(alice["user"]["id"]) as conn:
        assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 1
        assert conn.execute("SELECT count(*) AS n FROM credit_ledger").fetchone()["n"] == 1
        assert conn.execute("SELECT count(*) AS n FROM wallets").fetchone()["n"] == 1
    assert wallet_for(alice["user"]["id"])["reserved"] == 10


def test_rls_admin_policy_allows_reading_any_job(client, register_user):
    alice = register_user(email="alice@example.com")
    admin = register_user(email="admin@example.com")
    job_id = create_job(client, alice["headers"])["job_id"]

    # Not an admin yet: RLS returns nothing for Alice's job.
    with user_connection(admin["user"]["id"]) as conn:
        assert conn.execute("SELECT count(*) AS n FROM jobs WHERE id = %s", (job_id,)).fetchone()["n"] == 0

    with _admin_pool_connection() as conn:
        with conn.transaction():
            conn.execute("UPDATE users SET role = 'admin' WHERE id = %s", (admin["user"]["id"],))

    # Role is checked in the database on every request, so the existing token
    # now sees Alice's job through the admin RLS policy.
    response = client.get(f"/api/jobs/{job_id}", headers=admin["headers"])
    assert response.status_code == 200
    assert response.json()["id"] == job_id
    with user_connection(admin["user"]["id"]) as conn:
        assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 1


# ------------------------------------------------------- least privilege
def test_api_role_has_no_admin_or_ddl_privileges(client, register_user):
    register_user()
    with get_pool().connection() as conn:
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute(
                    "INSERT INTO users (id, email, password_hash, role) "
                    "VALUES (gen_random_uuid(), 'attacker@example.com', 'x', 'admin')"
                )
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("TRUNCATE jobs")
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("SET ROLE edxso_worker")
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("SELECT * FROM schema_migrations")
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("CREATE TABLE public.evil (id int)")
        # Role must not be superuser or bypass RLS.
        flags = conn.execute(
            "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert flags == {
            "rolsuper": False,
            "rolbypassrls": False,
            "rolcreaterole": False,
            "rolcreatedb": False,
        }


def test_worker_role_cannot_read_users(client, register_user):
    register_user()
    with get_worker_pool().connection() as conn:
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("SELECT * FROM users")
        with pytest.raises(errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("UPDATE users SET role = 'admin'")
    # But the worker can still claim and complete jobs (it does not use the API role).
    user = register_user()
    job_id = create_job(client, user["headers"])["job_id"]
    with get_worker_pool().connection() as conn:
        claimed = claim_job(conn, job_id)
    assert claimed["attempt"] == 1


def test_exporter_role_is_read_only_on_jobs(client, register_user):
    user = register_user()
    create_job(client, user["headers"])
    with psycopg.connect(EXPORTER_TEST_URL) as conn:
        with conn.transaction():
            assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
            assert conn.execute("SELECT count(*) FROM jobs WHERE status = 'queued'").fetchone()[0] == 1
        for sql in (
            "SELECT count(*) FROM wallets",
            "SELECT password_hash FROM users",
            "SELECT count(*) FROM credit_ledger",
            "UPDATE jobs SET status = 'succeeded'",
            "DELETE FROM jobs",
        ):
            with pytest.raises(errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute(sql)


# ----------------------------------------------------------- rate limits
def test_generate_rate_limit_returns_429_without_reserving_more_credits(
    client, register_user, settings
):
    user = register_user()
    with _admin_pool_connection() as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE wallets SET balance = 100000, reserved = 0 WHERE user_id = %s",
                (user["user"]["id"],),
            )

    limit = settings.rate_limit_generate_per_minute
    for i in range(limit):
        response = client.post(
            "/api/generate",
            headers={**user["headers"], "Idempotency-Key": f"rl-{i}"},
            json={},
        )
        assert response.status_code == 202, (i, response.text)

    blocked = client.post(
        "/api/generate",
        headers={**user["headers"], "Idempotency-Key": "rl-over"},
        json={},
    )
    assert blocked.status_code == 429
    assert "Rate limit exceeded" in blocked.json()["detail"]
    assert int(blocked.headers["Retry-After"]) >= 1

    # The rejected request neither created a job nor reserved credits.
    assert len(client.get("/api/jobs?limit=50", headers=user["headers"]).json()["items"]) == limit
    assert wallet_for(user["user"]["id"])["reserved"] == limit * settings.job_cost

    metrics = client.get("/metrics").text
    assert 'rate_limit_hits_total{reason="generate"}' in metrics

    # A different user has an independent budget.
    other = register_user()
    assert create_job(client, other["headers"])["created"] is True


def test_jobs_read_rate_limit_and_page_size_cap(client, register_user, settings, monkeypatch):
    user = register_user()
    other = register_user()

    # Scraping guard: a page can never return more than 50 jobs.
    assert client.get("/api/jobs?limit=51", headers=user["headers"]).status_code == 422
    assert client.get("/api/jobs?limit=999", headers=user["headers"]).status_code == 422
    assert client.get("/api/jobs?limit=50", headers=user["headers"]).status_code == 200

    monkeypatch.setattr(settings, "rate_limit_read_per_minute", 3)
    assert client.get("/api/jobs", headers=user["headers"]).status_code == 200
    assert client.get("/api/jobs", headers=user["headers"]).status_code == 200
    blocked = client.get("/api/jobs", headers=user["headers"])
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1
    # Single-job reads share the same bucket.
    assert client.get(f"/api/jobs/{'0' * 8}-0000-0000-0000-{'0' * 12}", headers=user["headers"]).status_code == 429

    # The other user is not affected by this user's bucket.
    assert client.get("/api/jobs", headers=other["headers"]).status_code == 200
    metrics = client.get("/metrics").text
    assert 'rate_limit_hits_total{reason="jobs_read"}' in metrics


# --------------------------------------------------------------- headers
def test_api_security_headers(client, register_user):
    user = register_user()
    response = client.get("/api/me", headers=user["headers"])
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Request-ID"]


def _admin_pool_connection():
    from app.db import get_admin_pool

    return get_admin_pool().connection()

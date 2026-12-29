"""Test configuration. Every test uses a dedicated Postgres database and Redis DB 1."""

from __future__ import annotations

import os
from uuid import uuid4

# ---------------------------------------------------------------------------
# Environment must be configured BEFORE importing application modules,
# because app.config.get_settings() is cached.
# ---------------------------------------------------------------------------
from psycopg.conninfo import conninfo_to_dict, make_conninfo

_base_url = os.environ.get(
    "DATABASE_URL", "postgresql://edxso:edxso@postgres:5432/edxso"
)
_test_params = conninfo_to_dict(_base_url)
_test_params["dbname"] = "edxso_test"
TEST_DATABASE_URL = make_conninfo(**_test_params)

os.environ.update(
    {
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": os.environ.get("TEST_REDIS_URL", "redis://redis:6379/1"),
        "QUEUE_NAME": "jobs-test",
        "WORK_MIN_SECONDS": "0",
        "WORK_MAX_SECONDS": "0",
        "FAIL_RATE": "0",
        "MAX_ATTEMPTS": "3",
        "INITIAL_CREDITS": "100",
        "JOB_COST": "10",
        "JWT_SECRET": "test-only-jwt-secret-that-is-long-enough-1234567890",
        "ACCESS_TOKEN_MINUTES": "15",
        "ADMIN_EMAIL": "admin@example.com",
        "ADMIN_PASSWORD": "test-admin-password-123",
        "HEARTBEAT_INTERVAL_SECONDS": "1",
        "STALE_RUNNING_SECONDS": "180",
        "RECONCILE_INTERVAL_SECONDS": "60",
        "QUEUED_GRACE_SECONDS": "10",
        "LOG_LEVEL": "WARNING",
        "APP_ENV": "test",
    }
)

import psycopg  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings, get_settings  # noqa: E402
from app.db import close_pool, get_pool, init_pool  # noqa: E402
from app.migrate import apply_migrations  # noqa: E402
from app.queueing import redis_connection  # noqa: E402


def _admin_connection() -> psycopg.Connection:
    params = conninfo_to_dict(TEST_DATABASE_URL)
    params["dbname"] = "postgres"
    return psycopg.connect(make_conninfo(**params), autocommit=True)


@pytest.fixture(scope="session")
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture(scope="session", autouse=True)
def test_database(settings: Settings):
    params = conninfo_to_dict(TEST_DATABASE_URL)
    dbname = params["dbname"]
    with _admin_connection() as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{dbname}"')
    apply_migrations(TEST_DATABASE_URL)
    init_pool(TEST_DATABASE_URL)
    redis_connection(settings).flushdb()
    yield
    close_pool()


@pytest.fixture(autouse=True)
def clean_state(test_database):
    with get_pool().connection() as conn:
        with conn.transaction():
            conn.execute(
                "TRUNCATE credit_ledger, jobs, wallets, users RESTART IDENTITY CASCADE"
            )
    redis_connection().flushdb()
    yield


@pytest.fixture
def client(test_database):
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def register_user(client):
    def _register(email: str | None = None, password: str = "test-password-123") -> dict:
        email = email or f"user-{uuid4().hex[:8]}@example.com"
        response = client.post(
            "/api/auth/register", json={"email": email, "password": password}
        )
        assert response.status_code == 201, response.text
        data = response.json()
        return {
            "email": email,
            "password": password,
            "token": data["access_token"],
            "user": data["user"],
            "headers": {"Authorization": f"Bearer {data['access_token']}"},
        }

    return _register


# ----------------------------------------------------------------- direct DB helpers
def wallet_for(user_id: str) -> dict:
    with get_pool().connection() as conn:
        with conn.transaction():
            row = conn.execute(
                "SELECT balance, reserved, balance - reserved AS available "
                "FROM wallets WHERE user_id = %s",
                (user_id,),
            ).fetchone()
    assert row is not None
    return dict(row)


def job_row(job_id: str) -> dict:
    with get_pool().connection() as conn:
        with conn.transaction():
            row = conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()
    assert row is not None
    return dict(row)


def ledger_rows(job_id: str) -> list[dict]:
    with get_pool().connection() as conn:
        with conn.transaction():
            rows = conn.execute(
                "SELECT type, amount FROM credit_ledger WHERE job_id = %s ORDER BY id",
                (job_id,),
            ).fetchall()
    return [dict(r) for r in rows]


def create_job(client: TestClient, headers: dict, idempotency_key: str | None = None) -> dict:
    key = idempotency_key or str(uuid4())
    response = client.post(
        "/api/generate", headers={**headers, "Idempotency-Key": key}, json={}
    )
    assert response.status_code == 202, response.text
    return response.json()

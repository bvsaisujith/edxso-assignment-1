"""Test configuration. Every test uses a dedicated Postgres database and Redis DB 1.

The application connects as least-privilege roles (edxso_api / edxso_worker);
tests use the owner/admin role only for migrations, fixtures and assertions.
"""

from __future__ import annotations

import os
from uuid import uuid4

# ---------------------------------------------------------------------------
# Environment must be configured BEFORE importing application modules,
# because app.config.get_settings() is cached.
# ---------------------------------------------------------------------------
from urllib.parse import urlsplit, urlunsplit

from psycopg.conninfo import conninfo_to_dict, make_conninfo

# Derive the test Redis URL (DB 1) from whatever REDIS_URL the test environment
# provides, so the same suite works in Compose (redis://redis:6379/0) and in
# GitHub Actions (redis://localhost:6379/0). TEST_REDIS_URL still overrides.
_redis_base = os.environ.get("REDIS_URL", "redis://redis:6379/0")
_redis_parts = urlsplit(_redis_base)
TEST_REDIS_URL = os.environ.get(
    "TEST_REDIS_URL",
    urlunsplit((_redis_parts.scheme, _redis_parts.netloc, "/1", "", "")),
)

# In Compose the tests service sets DATABASE_URL to the owner role with a
# password (pointing at edxso_test). Locally it defaults to the owner URL.
_base_url = os.environ.get(
    "DATABASE_URL", "postgresql://edxso:edxso@postgres:5432/edxso"
)
_base_params = conninfo_to_dict(_base_url)
_base_params["dbname"] = "edxso_test"
ADMIN_TEST_URL = make_conninfo(**_base_params)

API_DB_PASSWORD = os.environ.get("API_DB_PASSWORD") or "test-api-password"
WORKER_DB_PASSWORD = os.environ.get("WORKER_DB_PASSWORD") or "test-worker-password"
EXPORTER_DB_PASSWORD = os.environ.get("EXPORTER_DB_PASSWORD") or "test-exporter-password"


def _role_url(role: str, password: str) -> str:
    params = dict(_base_params)
    params["user"] = role
    params["password"] = password
    return make_conninfo(**params)


API_TEST_URL = _role_url("edxso_api", API_DB_PASSWORD)
WORKER_TEST_URL = _role_url("edxso_worker", WORKER_DB_PASSWORD)
EXPORTER_TEST_URL = _role_url("edxso_exporter", EXPORTER_DB_PASSWORD)

os.environ.update(
    {
        # Legacy/owner URL stays usable (e.g. for admin scripts); the API itself
        # uses API_DATABASE_URL below.
        "DATABASE_URL": ADMIN_TEST_URL,
        "API_DATABASE_URL": API_TEST_URL,
        "WORKER_DATABASE_URL": WORKER_TEST_URL,
        "ADMIN_DATABASE_URL": ADMIN_TEST_URL,
        "EXPORTER_DATABASE_URL": EXPORTER_TEST_URL,
        "POSTGRES_PASSWORD": str(_base_params.get("password", "")),
        "API_DB_PASSWORD": API_DB_PASSWORD,
        "WORKER_DB_PASSWORD": WORKER_DB_PASSWORD,
        "EXPORTER_DB_PASSWORD": EXPORTER_DB_PASSWORD,
        "REDIS_URL": TEST_REDIS_URL,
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
        "RATE_LIMIT_GENERATE_PER_MINUTE": "20",
        "RATE_LIMIT_READ_PER_MINUTE": "150",
        "RATE_LIMIT_ME_PER_MINUTE": "120",
        "LOG_LEVEL": "WARNING",
        "APP_ENV": "test",
    }
)

import psycopg  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings, get_settings  # noqa: E402
from app.db import close_pool, get_admin_pool, init_pool  # noqa: E402
from app.migrate import apply_migrations  # noqa: E402
from app.queueing import redis_connection  # noqa: E402


def _admin_connection() -> psycopg.Connection:
    params = dict(_base_params)
    params["dbname"] = "postgres"
    return psycopg.connect(make_conninfo(**params), autocommit=True)


@pytest.fixture(scope="session")
def settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture(scope="session", autouse=True)
def test_database(settings: Settings):
    dbname = _base_params["dbname"]
    with _admin_connection() as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{dbname}"')
    # Roles are bootstrapped cluster-wide, then migrations run as the owner.
    apply_migrations(ADMIN_TEST_URL, settings=settings)
    init_pool(API_TEST_URL)
    redis_connection(settings).flushdb()
    yield
    close_pool()


@pytest.fixture(autouse=True)
def clean_state(test_database):
    # TRUNCATE needs owner rights; the API role has no TRUNCATE privilege.
    with get_admin_pool().connection() as conn:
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
# These helpers intentionally use the owner/admin pool: they set up and assert
# on state across users, which no application role is allowed to do.
def wallet_for(user_id: str) -> dict:
    with get_admin_pool().connection() as conn:
        with conn.transaction():
            row = conn.execute(
                "SELECT balance, reserved, balance - reserved AS available "
                "FROM wallets WHERE user_id = %s",
                (user_id,),
            ).fetchone()
    assert row is not None
    return dict(row)


def job_row(job_id: str) -> dict:
    with get_admin_pool().connection() as conn:
        with conn.transaction():
            row = conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()
    assert row is not None
    return dict(row)


def ledger_rows(job_id: str) -> list[dict]:
    with get_admin_pool().connection() as conn:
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

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from psycopg import Connection
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

logger = logging.getLogger(__name__)

# Three pools for three database roles:
#   API pool     -> edxso_api (least privilege; row level security enforced)
#   worker pool  -> edxso_worker (jobs/wallets/ledger only; no users access)
#   admin pool   -> owner/migration role (migrations, admin bootstrap, tests)
_api_pool: ConnectionPool | None = None
_worker_pool: ConnectionPool | None = None
_admin_pool: ConnectionPool | None = None


def _with_password(url: str, password: str) -> str:
    """Inject a password when the connection URL does not carry one."""
    if not url:
        return url
    params = conninfo_to_dict(url)
    if not params.get("password") and password:
        params["password"] = password
    return make_conninfo(**params)


def _open_pool(url: str, *, max_size: int, name: str) -> ConnectionPool:
    return ConnectionPool(
        conninfo=url,
        min_size=1,
        max_size=max_size,
        timeout=10.0,
        open=True,
        kwargs={"row_factory": dict_row},
        name=name,
    )


def _api_url() -> str:
    settings = get_settings()
    return _with_password(settings.api_database_url or settings.database_url, settings.api_db_password)


def _worker_url() -> str:
    settings = get_settings()
    return _with_password(
        settings.worker_database_url or settings.database_url, settings.worker_db_password
    )


def _admin_url() -> str:
    settings = get_settings()
    return _with_password(settings.admin_database_url or settings.database_url, settings.postgres_password)


def admin_connection_url() -> str:
    """Owner/migration connection URL, for app.migrate only."""
    return _admin_url()


def init_pool(database_url: str | None = None, *, max_size: int = 10) -> ConnectionPool:
    """(Re)create the API-role pool. Used by the API and by tests."""
    global _api_pool
    if _api_pool is not None:
        _api_pool.close()
    _api_pool = _open_pool(database_url or _api_url(), max_size=max_size, name="edxso-api")
    return _api_pool


def get_pool() -> ConnectionPool:
    """API-role pool: every query runs under RLS for the current app.user_id."""
    global _api_pool
    if _api_pool is None:
        init_pool()
    assert _api_pool is not None
    return _api_pool


def get_worker_pool() -> ConnectionPool:
    global _worker_pool
    if _worker_pool is None:
        _worker_pool = _open_pool(_worker_url(), max_size=4, name="edxso-worker")
    return _worker_pool


def get_admin_pool() -> ConnectionPool:
    """Owner/administrator pool for migrations, admin bootstrap and tests only."""
    global _admin_pool
    if _admin_pool is None:
        _admin_pool = _open_pool(_admin_url(), max_size=4, name="edxso-admin")
    return _admin_pool


def close_pool() -> None:
    global _api_pool, _worker_pool, _admin_pool
    for pool in (_api_pool, _worker_pool, _admin_pool):
        if pool is not None:
            pool.close()
    _api_pool = None
    _worker_pool = None
    _admin_pool = None


@contextmanager
def user_connection(user_id: str) -> Iterator[Connection]:
    """Transaction-scoped connection acting as one user under Postgres RLS.

    Sets the transaction-local GUC ``app.user_id`` that the RLS policies read.
    Because it is ``set_config(..., true)`` (SET LOCAL), the value is cleared
    when the transaction ends and never leaks to the next request reusing the
    pooled connection. Admin role checks are done inside the policy from the
    users table, not from a client-supplied flag.
    """
    with get_pool().connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.user_id', %s, true)", (str(user_id),))
            yield conn


def check_db() -> bool:
    try:
        with get_pool().connection(timeout=2.0) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:  # pragma: no cover - exercised by readiness failure
        logger.exception("database readiness check failed")
        return False

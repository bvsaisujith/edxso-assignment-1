from __future__ import annotations

import logging

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings

logger = logging.getLogger(__name__)

_pool: ConnectionPool | None = None


def init_pool(database_url: str | None = None, *, max_size: int = 10) -> ConnectionPool:
    """(Re)create the process-wide connection pool."""
    global _pool
    if _pool is not None:
        _pool.close()
    url = database_url or get_settings().database_url
    _pool = ConnectionPool(
        conninfo=url,
        min_size=1,
        max_size=max_size,
        timeout=5.0,
        open=True,
        kwargs={"row_factory": dict_row},
        name="edxso",
    )
    return _pool


def get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        init_pool()
    assert _pool is not None
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def check_db() -> bool:
    try:
        with get_pool().connection(timeout=2.0) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:  # pragma: no cover - exercised by readiness failure
        logger.exception("database readiness check failed")
        return False

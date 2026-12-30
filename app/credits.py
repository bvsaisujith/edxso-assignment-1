"""Job + credit state transitions. Every money-moving step runs in one transaction.

Credit model
------------
wallets.balance  = total credits owned
wallets.reserved = credits held for jobs that are queued/running
available        = balance - reserved

reserve  : reserved += cost                         (job created, status=queued)
capture  : balance -= cost, reserved -= cost        (job succeeded; exactly once)
release  : reserved -= cost                         (job finally failed; exactly once)

The (job_id, type) unique constraint on credit_ledger makes double capture or
double release impossible even if a caller misbehaves.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

import psycopg
from psycopg import errors

logger = logging.getLogger("app.credits")


class InsufficientCredits(Exception):
    def __init__(self, available: int, required: int):
        super().__init__(f"insufficient credits: available={available} required={required}")
        self.available = available
        self.required = required


class WalletNotFound(Exception):
    pass


_JOB_COLUMNS = (
    "id, user_id, status, attempt, max_attempts, cost, idempotency_key, "
    "request_id, heartbeat_at, error, created_at, updated_at, started_at, finished_at"
)


def create_job_with_reservation(
    conn: psycopg.Connection,
    *,
    user_id: str,
    idempotency_key: str,
    request_id: str | None,
    cost: int,
    max_attempts: int,
) -> tuple[dict[str, Any], bool]:
    """Return (job, created). Repeating the same key returns the existing job."""
    job_id = str(uuid4())
    try:
        with conn.transaction():
            existing = conn.execute(
                f"SELECT {_JOB_COLUMNS} FROM jobs WHERE user_id = %s AND idempotency_key = %s",
                (user_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return dict(existing), False

            wallet = conn.execute(
                "SELECT balance, reserved FROM wallets WHERE user_id = %s FOR UPDATE",
                (user_id,),
            ).fetchone()
            if wallet is None:
                raise WalletNotFound(user_id)
            available = wallet["balance"] - wallet["reserved"]
            if available < cost:
                raise InsufficientCredits(available=available, required=cost)

            conn.execute(
                "UPDATE wallets SET reserved = reserved + %s, updated_at = now() "
                "WHERE user_id = %s",
                (cost, user_id),
            )
            row = conn.execute(
                f"""
                INSERT INTO jobs (id, user_id, status, attempt, max_attempts, cost,
                                  idempotency_key, request_id)
                VALUES (%s, %s, 'queued', 0, %s, %s, %s, %s)
                RETURNING {_JOB_COLUMNS}
                """,
                (job_id, user_id, max_attempts, cost, idempotency_key, request_id),
            ).fetchone()
            conn.execute(
                "INSERT INTO credit_ledger (job_id, type, amount) VALUES (%s, 'reserve', %s)",
                (job_id, cost),
            )
            return dict(row), True
    except errors.UniqueViolation:
        # Two concurrent requests used the same Idempotency-Key. The loser's
        # reservation was rolled back; return the winner's job.
        with conn.transaction():
            existing = conn.execute(
                f"SELECT {_JOB_COLUMNS} FROM jobs WHERE user_id = %s AND idempotency_key = %s",
                (user_id, idempotency_key),
            ).fetchone()
        if existing is None:
            raise
        return dict(existing), False


def claim_job(conn: psycopg.Connection, job_id: str) -> dict[str, Any] | None:
    """Move queued -> running atomically. Returns None if not claimable."""
    with conn.transaction():
        row = conn.execute(
            f"""
            UPDATE jobs
               SET status = 'running',
                   attempt = attempt + 1,
                   started_at = COALESCE(started_at, now()),
                   heartbeat_at = now(),
                   error = NULL,
                   updated_at = now()
             WHERE id = %s AND status = 'queued'
            RETURNING {_JOB_COLUMNS}
            """,
            (job_id,),
        ).fetchone()
        return dict(row) if row else None


def touch_heartbeat(conn: psycopg.Connection, job_id: str, attempt: int) -> bool:
    with conn.transaction():
        cur = conn.execute(
            "UPDATE jobs SET heartbeat_at = now(), updated_at = now() "
            "WHERE id = %s AND status = 'running' AND attempt = %s",
            (job_id, attempt),
        )
        return cur.rowcount == 1


def complete_job_success(conn: psycopg.Connection, job_id: str, attempt: int) -> bool:
    """Mark succeeded and capture credits, only if we still own this attempt."""
    with conn.transaction():
        row = conn.execute(
            "SELECT id, user_id, status, attempt, cost FROM jobs WHERE id = %s FOR UPDATE",
            (job_id,),
        ).fetchone()
        if row is None or row["status"] != "running" or row["attempt"] != attempt:
            logger.warning(
                "stale success ignored",
                extra={"job_id": job_id, "attempt": attempt},
            )
            return False
        conn.execute(
            "UPDATE jobs SET status = 'succeeded', finished_at = now(), "
            "heartbeat_at = now(), error = NULL, updated_at = now() WHERE id = %s",
            (job_id,),
        )
        cur = conn.execute(
            "UPDATE wallets SET balance = balance - %s, reserved = reserved - %s, "
            "updated_at = now() WHERE user_id = %s AND reserved >= %s",
            (row["cost"], row["cost"], row["user_id"], row["cost"]),
        )
        if cur.rowcount != 1:
            raise RuntimeError(f"wallet reservation missing for job {job_id}")
        conn.execute(
            "INSERT INTO credit_ledger (job_id, type, amount) VALUES (%s, 'capture', %s)",
            (job_id, row["cost"]),
        )
        return True


def _release_reservation(conn: psycopg.Connection, user_id: str, cost: int, job_id: str) -> None:
    cur = conn.execute(
        "UPDATE wallets SET reserved = reserved - %s, updated_at = now() "
        "WHERE user_id = %s AND reserved >= %s",
        (cost, user_id, cost),
    )
    if cur.rowcount != 1:
        raise RuntimeError(f"wallet reservation missing for job {job_id}")
    conn.execute(
        "INSERT INTO credit_ledger (job_id, type, amount) VALUES (%s, 'release', %s)",
        (job_id, cost),
    )


def handle_job_failure(
    conn: psycopg.Connection, job_id: str, attempt: int, error: str
) -> tuple[str, bool]:
    """Requeue if attempts remain, otherwise fail and release the reservation.

    Returns (state, should_requeue) where state is 'queued', 'failed' or 'stale'.
    """
    with conn.transaction():
        row = conn.execute(
            "SELECT id, user_id, status, attempt, max_attempts, cost FROM jobs "
            "WHERE id = %s FOR UPDATE",
            (job_id,),
        ).fetchone()
        if row is None or row["status"] != "running" or row["attempt"] != attempt:
            return "stale", False
        if row["attempt"] < row["max_attempts"]:
            conn.execute(
                "UPDATE jobs SET status = 'queued', heartbeat_at = NULL, error = %s, "
                "updated_at = now() WHERE id = %s",
                (error[:500], job_id),
            )
            return "queued", True
        conn.execute(
            "UPDATE jobs SET status = 'failed', finished_at = now(), heartbeat_at = now(), "
            "error = %s, updated_at = now() WHERE id = %s",
            (error[:500], job_id),
        )
        _release_reservation(conn, row["user_id"], row["cost"], job_id)
        return "failed", False


def recover_stale_job(
    conn: psycopg.Connection, job_id: str, stale_seconds: int
) -> tuple[str, bool]:
    """Recover one running job whose heartbeat is stale.

    Returns (state, should_requeue) where state is 'queued', 'failed' or 'skipped'.
    """
    with conn.transaction():
        row = conn.execute(
            """
            SELECT id, user_id, status, attempt, max_attempts, cost
              FROM jobs
             WHERE id = %s
               AND status = 'running'
               AND (heartbeat_at IS NULL OR heartbeat_at < now() - make_interval(secs => %s))
             FOR UPDATE SKIP LOCKED
            """,
            (job_id, stale_seconds),
        ).fetchone()
        if row is None:
            return "skipped", False
        if row["attempt"] >= row["max_attempts"]:
            conn.execute(
                "UPDATE jobs SET status = 'failed', finished_at = now(), heartbeat_at = now(), "
                "error = 'worker heartbeat expired; max attempts reached', updated_at = now() "
                "WHERE id = %s",
                (job_id,),
            )
            _release_reservation(conn, row["user_id"], row["cost"], job_id)
            return "failed", False
        conn.execute(
            "UPDATE jobs SET status = 'queued', heartbeat_at = NULL, "
            "error = 'recovered after stale worker heartbeat', updated_at = now() "
            "WHERE id = %s",
            (job_id,),
        )
        return "queued", True


def get_job_for_user(
    conn: psycopg.Connection, job_id: str, user_id: str, is_admin: bool
) -> dict[str, Any] | None:
    with conn.transaction():
        row = conn.execute(
            f"SELECT {_JOB_COLUMNS} FROM jobs WHERE id = %s", (job_id,)
        ).fetchone()
    if row is None:
        return None
    # Non-owners get the same 404 as a missing job so job IDs cannot be probed.
    if not is_admin and str(row["user_id"]) != str(user_id):
        return None
    return dict(row)


def get_wallet(conn: psycopg.Connection, user_id: str) -> dict[str, Any] | None:
    with conn.transaction():
        row = conn.execute(
            "SELECT balance, reserved, balance - reserved AS available, updated_at "
            "FROM wallets WHERE user_id = %s",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def list_jobs_for_user(
    conn: psycopg.Connection, user_id: str, limit: int = 20
) -> list[dict[str, Any]]:
    with conn.transaction():
        rows = conn.execute(
            f"SELECT {_JOB_COLUMNS} FROM jobs WHERE user_id = %s ORDER BY created_at DESC LIMIT %s",
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]

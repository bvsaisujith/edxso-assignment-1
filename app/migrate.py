"""Bootstrap database roles and apply numbered SQL migrations in order.

Safe to run repeatedly. Must run with the owner/admin database URL
(ADMIN_DATABASE_URL, or legacy DATABASE_URL), because creating roles and
tables needs owner rights.

Roles (least privilege; none of them bypasses RLS):
  edxso_api       runtime for the API; RLS restricts every row to the caller
  edxso_worker    worker + reconciler; jobs/wallets/ledger only, no users access
  edxso_exporter  read-only metrics exporter; SELECT on jobs only
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import psycopg
from psycopg import sql

from app.config import Settings, get_settings
from app.db import admin_connection_url
from app.logging_config import configure_logging

logger = logging.getLogger("app.migrate")
MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def ensure_roles(conn: psycopg.Connection, settings: Settings) -> None:
    """Create or update the three application roles. Idempotent."""
    roles = [
        ("edxso_api", settings.api_db_password, "API runtime role (RLS enforced)"),
        ("edxso_worker", settings.worker_db_password, "Worker/reconciler role (RLS policies)"),
        ("edxso_exporter", settings.exporter_db_password, "Metrics exporter role (read-only)"),
    ]
    for name, password, comment in roles:
        if not password:
            raise RuntimeError(
                f"Missing password for database role {name}. Set API_DB_PASSWORD, "
                "WORKER_DB_PASSWORD and EXPORTER_DB_PASSWORD in .env."
            )
        ident = sql.Identifier(name)
        password_literal = sql.Literal(password)
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
        if exists:
            conn.execute(
                sql.SQL(
                    "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(ident, password_literal)
            )
        else:
            conn.execute(
                sql.SQL(
                    "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(ident, password_literal)
            )
            logger.info("database role created", extra={"role": name})
        conn.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(ident, sql.Literal(comment)))


def apply_migrations(database_url: str, *, settings: Settings | None = None) -> list[str]:
    """Bootstrap roles then apply pending migrations. Returns applied versions."""
    settings = settings or get_settings()
    applied_now: list[str] = []

    # Roles are cluster-wide, so bootstrap them outside any migration transaction.
    with psycopg.connect(database_url, autocommit=True) as admin_conn:
        ensure_roles(admin_conn, settings)

    with psycopg.connect(database_url, autocommit=False) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        conn.execute("REVOKE ALL ON TABLE schema_migrations FROM PUBLIC")
        conn.commit()
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            version = path.name
            with conn.transaction():
                # Serialise concurrent migrators (e.g. multiple deploy jobs).
                conn.execute("SELECT pg_advisory_xact_lock(hashtext('edxso_schema_migrations'))")
                cur = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = %s", (version,)
                )
                if cur.fetchone():
                    continue
                sql_text = path.read_text(encoding="utf-8")
                conn.execute(sql_text)
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                )
                applied_now.append(version)
                logger.info("applied migration", extra={"migration": version})
    return applied_now


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    applied = apply_migrations(admin_connection_url(), settings=settings)
    logger.info("migrations complete", extra={"applied": applied})
    return 0


if __name__ == "__main__":
    sys.exit(main())

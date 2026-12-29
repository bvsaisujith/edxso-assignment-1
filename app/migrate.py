"""Apply numbered SQL migrations in order. Safe to run repeatedly."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import psycopg

from app.config import get_settings
from app.logging_config import configure_logging

logger = logging.getLogger("app.migrate")
MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def apply_migrations(database_url: str) -> list[str]:
    applied_now: list[str] = []
    with psycopg.connect(database_url, autocommit=False) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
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
                sql = path.read_text(encoding="utf-8")
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                )
                applied_now.append(version)
                logger.info("applied migration", extra={"migration": version})
    return applied_now


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    applied = apply_migrations(settings.database_url)
    logger.info("migrations complete", extra={"applied": applied})
    return 0


if __name__ == "__main__":
    sys.exit(main())

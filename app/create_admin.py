"""Create or promote the admin account from ADMIN_EMAIL / ADMIN_PASSWORD."""

from __future__ import annotations

import logging
import sys
from uuid import uuid4

from app.config import get_settings
from app.db import get_admin_pool
from app.logging_config import configure_logging
from app.security import hash_password

logger = logging.getLogger("app.create_admin")


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    email = settings.admin_email.strip().lower()
    password_hash = hash_password(settings.admin_password)
    with get_admin_pool().connection() as conn:
        with conn.transaction():
            row = conn.execute(
                "SELECT id FROM users WHERE email = %s FOR UPDATE", (email,)
            ).fetchone()
            if row is None:
                user_id = str(uuid4())
                conn.execute(
                    "INSERT INTO users (id, email, password_hash, role) VALUES (%s, %s, %s, 'admin')",
                    (user_id, email, password_hash),
                )
                conn.execute(
                    "INSERT INTO wallets (user_id, balance, reserved) VALUES (%s, %s, 0)",
                    (user_id, settings.initial_credits),
                )
                logger.info("admin created", extra={"user_id": user_id})
            else:
                user_id = str(row["id"])
                conn.execute(
                    "UPDATE users SET password_hash = %s, role = 'admin' WHERE id = %s",
                    (password_hash, user_id),
                )
                logger.info("admin updated", extra={"user_id": user_id})
    return 0


if __name__ == "__main__":
    sys.exit(main())

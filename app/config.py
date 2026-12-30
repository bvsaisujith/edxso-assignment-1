from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables / .env."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = "development"
    log_level: str = "INFO"

    # Legacy/owner URL. Kept so an image from before the hardening release can
    # still be rolled back after migration 002 (it connects as the table owner,
    # which keeps access through owner RLS policies).
    database_url: str = "postgresql://edxso:edxso@postgres:5432/edxso"
    # API runtime role (edxso_api): least privilege, row level security enforced.
    api_database_url: str = "postgresql://edxso_api@postgres:5432/edxso"
    # Worker/reconciler role (edxso_worker): jobs/wallets/ledger only, no users access.
    worker_database_url: str = "postgresql://edxso_worker@postgres:5432/edxso"
    # Owner/migration role: migrations, admin bootstrap and tests only.
    admin_database_url: str = ""
    # Read-only metrics exporter role (edxso_exporter): SELECT on jobs only.
    exporter_database_url: str = "postgresql://edxso_exporter@postgres:5432/edxso"
    # Passwords are injected into the connection URLs above (URLs in .env carry
    # no password for the application roles).
    postgres_password: str = ""
    api_db_password: str = ""
    worker_db_password: str = ""
    exporter_db_password: str = ""
    redis_url: str = "redis://redis:6379/0"
    queue_name: str = "jobs"

    jwt_secret: str = Field(default="dev-only-insecure-secret-change-me-please-32b", min_length=32)
    access_token_minutes: int = 15
    admin_email: str = "admin@example.com"
    admin_password: str = "change-me-admin-password"

    # Per-user Redis rate limits (requests per window).
    rate_limit_generate_per_minute: int = 20
    rate_limit_read_per_minute: int = 150
    rate_limit_me_per_minute: int = 120
    rate_limit_window_seconds: int = 60

    initial_credits: int = 100
    job_cost: int = 10
    max_attempts: int = 3

    fail_rate: float = 0.0
    work_min_seconds: float = 30.0
    work_max_seconds: float = 90.0
    heartbeat_interval_seconds: float = 10.0
    stale_running_seconds: int = 180
    reconcile_interval_seconds: int = 60
    queued_grace_seconds: int = 10

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def _validate_ranges(self) -> "Settings":
        if not 0.0 <= self.fail_rate <= 1.0:
            raise ValueError("FAIL_RATE must be between 0 and 1")
        if self.work_min_seconds < 0 or self.work_max_seconds < self.work_min_seconds:
            raise ValueError("WORK_MIN_SECONDS / WORK_MAX_SECONDS are invalid")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError("HEARTBEAT_INTERVAL_SECONDS must be positive")
        if self.stale_running_seconds <= 0:
            raise ValueError("STALE_RUNNING_SECONDS must be positive")
        if self.reconcile_interval_seconds <= 0:
            raise ValueError("RECONCILE_INTERVAL_SECONDS must be positive")
        if self.job_cost < 1:
            raise ValueError("JOB_COST must be at least 1")
        if self.max_attempts < 1:
            raise ValueError("MAX_ATTEMPTS must be at least 1")
        if self.access_token_minutes < 1:
            raise ValueError("ACCESS_TOKEN_MINUTES must be at least 1")
        if self.app_env == "production" and "change-me" in self.jwt_secret.lower():
            raise ValueError("JWT_SECRET must be changed in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables / .env."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql://edxso:edxso@postgres:5432/edxso"
    redis_url: str = "redis://redis:6379/0"
    queue_name: str = "jobs"

    jwt_secret: str = Field(default="dev-only-insecure-secret-change-me-please-32b", min_length=32)
    access_token_minutes: int = 15
    admin_email: str = "admin@example.test"
    admin_password: str = "change-me-admin-password"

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

    @field_validator("fail_rate")
    @classmethod
    def _valid_fail_rate(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("FAIL_RATE must be between 0.0 and 1.0")
        return value

    @model_validator(mode="after")
    def _valid_work_window(self) -> "Settings":
        if self.work_max_seconds < self.work_min_seconds:
            raise ValueError("WORK_MAX_SECONDS must be >= WORK_MIN_SECONDS")
        if self.max_attempts < 1:
            raise ValueError("MAX_ATTEMPTS must be >= 1")
        if self.job_cost < 1 or self.initial_credits < 0:
            raise ValueError("JOB_COST must be >= 1 and INITIAL_CREDITS >= 0")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()

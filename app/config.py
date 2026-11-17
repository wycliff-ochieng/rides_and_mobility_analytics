"""Application settings, loaded from the environment (and .env for local dev)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "RideWave"
    app_version: str = "0.1.0"
    environment: str = "local"

    # --- database -----------------------------------------------------------
    database_url: str = "postgresql+psycopg://ridewave:ridewave@localhost:5432/ridewave"
    test_database_url: str = (
        "postgresql+psycopg://ridewave:ridewave@localhost:5432/ridewave_test"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_echo: bool = False

    # --- api ----------------------------------------------------------------
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    log_level: str = "INFO"
    log_format: str = "json"  # json | text

    # --- business rules -----------------------------------------------------
    platform_fee_rate: float = Field(default=0.20, ge=0, le=1)
    payment_failure_rate: float = Field(default=0.03, ge=0, le=1)
    payment_retry_success_rate: float = Field(default=0.90, ge=0, le=1)
    #: A requested ride older than this can no longer be accepted.
    ride_accept_timeout_seconds: int = 15 * 60

    # --- simulator ----------------------------------------------------------
    sim_seed: int = 42
    sim_api_url: str = "http://localhost:8000"
    sim_metrics_port: int = 9101
    sim_riders: int = 5000
    sim_drivers: int = 1000
    sim_months: int = 12
    sim_acceleration: float = 60.0  # 1 real second = 60 simulated seconds
    sim_requests_per_1000_riders_hour: float = 70.0
    sim_live_concurrency: int = 32

    @property
    def sync_database_url(self) -> str:
        """Same URL; the psycopg dialect serves both sync and async engines."""
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

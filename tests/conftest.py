"""Shared test fixtures.

The suite runs against a real PostgreSQL database (``ridewave_test``) because
the behaviour under test — row locks, partial unique indexes, check constraints,
enum types — only exists in the database.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://ridewave:ridewave@localhost:5432/ridewave_test",
)

# Must be set before app.config is imported anywhere.
os.environ["DATABASE_URL"] = TEST_URL
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("LOG_FORMAT", "text")
os.environ.setdefault("PAYMENT_FAILURE_RATE", "0")

import pytest  # noqa: E402
import sqlalchemy as sa  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.main import app  # noqa: E402
from app.surge import reset_surge_cache  # noqa: E402

sync_engine = sa.create_engine(TEST_URL, future=True, poolclass=sa.pool.NullPool)

TABLES = (
    "ride_status_history",
    "ride_ratings",
    "payments",
    "fares",
    "rides",
    "driver_vehicles",
    "driver_locations_latest",
    "vehicles",
    "drivers",
    "riders",
    "locations",
)


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    """Apply migrations to the test database once per session."""
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": TEST_URL},
        check=True,
        capture_output=True,
    )


@pytest.fixture(autouse=True)
def clean_state(migrated_database: None) -> None:
    """Truncate everything before each test so tests are order-independent."""
    with sync_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    reset_surge_cache()


@pytest.fixture
def db() -> sa.Engine:
    """Sync engine for direct-SQL assertions."""
    return sync_engine


@pytest.fixture
async def client() -> AsyncClient:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c

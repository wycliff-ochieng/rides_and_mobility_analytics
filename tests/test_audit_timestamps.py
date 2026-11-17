"""Audit trigger behaviour: wall clock, session clock, explicit values, no-ops."""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from tests.helpers import create_rider

UTC = timezone.utc

AUDITED_TABLES = (
    "riders",
    "drivers",
    "vehicles",
    "locations",
    "driver_vehicles",
    "rides",
    "fares",
    "payments",
)


def _insert_location(conn, *, city: str = "Audit City", created_at=None, updated_at=None) -> int:
    return conn.execute(
        text(
            """
            INSERT INTO locations
                (address_line, city, state, zip_code, latitude, longitude, created_at, updated_at)
            VALUES
                (:address_line, :city, 'TS', '00000', 0.0, 0.0, :created_at, :updated_at)
            RETURNING id
            """
        ),
        {
            "address_line": f"1 {city} Street",
            "city": city,
            "created_at": created_at,
            "updated_at": updated_at,
        },
    ).scalar_one()


def _audit_values(db, location_id: int) -> tuple[datetime, datetime]:
    with db.begin() as conn:
        row = conn.execute(
            text("SELECT created_at, updated_at FROM locations WHERE id = :id"),
            {"id": location_id},
        ).one()
    return row.created_at, row.updated_at


def test_insert_stamps_created_and_updated(db) -> None:
    with db.begin() as conn:
        location_id = _insert_location(conn)
    created_at, updated_at = _audit_values(db, location_id)
    assert created_at is not None
    assert updated_at == created_at


def test_explicit_values_survive_insert(db) -> None:
    historical = datetime(2025, 3, 1, 10, 0, tzinfo=UTC)
    with db.begin() as conn:
        location_id = _insert_location(conn, created_at=historical, updated_at=historical)
    created_at, updated_at = _audit_values(db, location_id)
    assert created_at == historical
    assert updated_at == historical


def test_update_moves_updated_at(db) -> None:
    with db.begin() as conn:
        location_id = _insert_location(conn)
    created_at, first_updated = _audit_values(db, location_id)
    time.sleep(0.01)
    with db.begin() as conn:
        conn.execute(
            text("UPDATE locations SET city = 'Renamed' WHERE id = :id"), {"id": location_id}
        )
    _, second_updated = _audit_values(db, location_id)
    assert second_updated > first_updated
    assert created_at == created_at


def test_noop_update_keeps_updated_at(db) -> None:
    with db.begin() as conn:
        location_id = _insert_location(conn)
    _, before = _audit_values(db, location_id)
    time.sleep(0.01)
    with db.begin() as conn:
        conn.execute(
            text("UPDATE locations SET city = city WHERE id = :id"), {"id": location_id}
        )
    _, after = _audit_values(db, location_id)
    assert after == before


def test_session_clock_stamps_insert(db) -> None:
    historical = datetime(2024, 6, 1, 8, 30, tzinfo=UTC)
    with db.begin() as conn:
        conn.execute(text("SELECT set_config('app.clock', :at, true)"), {"at": historical.isoformat()})
        location_id = _insert_location(conn)
    created_at, updated_at = _audit_values(db, location_id)
    assert created_at == historical
    assert updated_at == historical


def test_explicit_values_win_over_session_clock(db) -> None:
    clock = datetime(2024, 6, 1, 8, 30, tzinfo=UTC)
    explicit = datetime(2023, 1, 2, 3, 4, tzinfo=UTC)
    with db.begin() as conn:
        conn.execute(text("SELECT set_config('app.clock', :at, true)"), {"at": clock.isoformat()})
        location_id = _insert_location(conn, created_at=explicit, updated_at=explicit)
    created_at, updated_at = _audit_values(db, location_id)
    assert created_at == explicit
    assert updated_at == explicit


def test_session_clock_is_transaction_local(db) -> None:
    historical = datetime(2024, 6, 1, 8, 30, tzinfo=UTC)
    with db.begin() as conn:
        location_id = _insert_location(conn)

    with db.begin() as conn:
        conn.execute(text("SELECT set_config('app.clock', :at, true)"), {"at": historical.isoformat()})
        conn.execute(
            text("UPDATE locations SET city = 'Clocked' WHERE id = :id"), {"id": location_id}
        )
    _, clocked = _audit_values(db, location_id)
    assert clocked == historical

    time.sleep(0.01)
    with db.begin() as conn:
        conn.execute(
            text("UPDATE locations SET city = 'Wall clock' WHERE id = :id"), {"id": location_id}
        )
    _, wall_clock = _audit_values(db, location_id)
    assert wall_clock > historical


@pytest.mark.parametrize("table", AUDITED_TABLES)
def test_every_mutable_table_has_a_trigger(db, table: str) -> None:
    with db.begin() as conn:
        count = conn.execute(
            text(
                "SELECT count(*) FROM pg_trigger "
                "WHERE tgrelid = CAST(:table AS regclass) AND NOT tgisinternal"
            ),
            {"table": table},
        ).scalar_one()
    assert count >= 1


async def test_api_writes_are_stamped(client, db) -> None:
    rider = await create_rider(client)
    with db.begin() as conn:
        row = conn.execute(
            text("SELECT created_at, updated_at FROM riders WHERE id = :id"),
            {"id": rider["id"]},
        ).one()
    assert row.updated_at is not None
    assert abs((row.updated_at - row.created_at).total_seconds()) < 1

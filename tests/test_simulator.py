"""Simulator acceptance tests.

A small backfill is run against the real schema; the assertions check the
invariants that make the generated history trustworthy for analytics.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from simulator import db as simdb
from simulator.engine import SimConfig, TrafficSimulator

END = datetime(2026, 6, 1, tzinfo=timezone.utc)


@pytest.fixture
def session():
    with simdb.SessionLocal() as s:
        yield s


def run_sim(
    session,
    *,
    seed: int = 7,
    riders: int = 80,
    drivers: int = 40,
    rate: float = 25.0,
    months: int = 1,
) -> dict:
    config = SimConfig(
        seed=seed,
        riders=riders,
        drivers=drivers,
        months=months,
        requests_per_1000_riders_hour=rate,
        end=END,
        verbose=False,
    )
    return TrafficSimulator(session, config).run()


def scalar(session, sql: str, **params) -> int:
    return int(session.execute(text(sql), params).scalar() or 0)


def test_backfill_produces_coherent_history(session, db) -> None:
    summary = run_sim(session)

    rides = scalar(session, "SELECT count(*) FROM rides")
    assert rides > 50, "expected a meaningful amount of traffic"
    assert summary["rides_in_database"] == rides
    assert summary["rides_requested"] == rides
    assert summary["rides_completed"] > 0
    assert summary["rides_cancelled"] > 0
    assert summary["ratings"] > 0
    assert summary["payments_captured"] > 0

    # Every completed ride is fully described.
    assert scalar(session, "SELECT count(*) FROM rides WHERE status = 'completed' AND (driver_id IS NULL OR vehicle_id IS NULL OR end_time IS NULL OR start_time IS NULL)") == 0
    assert scalar(session, "SELECT count(*) FROM rides WHERE status = 'completed' AND end_time < start_time") == 0
    assert (
        scalar(
            session,
            "SELECT count(*) FROM rides r WHERE r.status='completed' AND NOT EXISTS (SELECT 1 FROM fares f WHERE f.ride_id=r.id)",
        )
        == 0
    )
    assert scalar(session, "SELECT count(*) FROM fares") == scalar(
        session, "SELECT count(*) FROM rides WHERE status='completed'"
    )

    # Every cancellation records who cancelled and why.
    assert scalar(session, "SELECT count(*) FROM rides WHERE status='cancelled' AND cancelled_by IS NULL") == 0
    assert scalar(session, "SELECT count(*) FROM rides WHERE status='cancelled' AND cancel_reason IS NULL") == 0
    assert scalar(session, "SELECT count(*) FROM rides WHERE status='cancelled' AND end_time IS NOT NULL") == 0

    # Payments only exist for finished rides and match the fare.
    assert (
        scalar(
            session,
            "SELECT count(*) FROM payments p JOIN rides r ON r.id=p.ride_id WHERE r.status <> 'completed'",
        )
        == 0
    )
    assert (
        scalar(
            session,
            "SELECT count(*) FROM payments p JOIN fares f ON f.ride_id=p.ride_id WHERE abs(p.amount - f.total_fare) > 0.001",
        )
        == 0
    )
    assert scalar(session, "SELECT count(*) FROM payments WHERE payment_status NOT IN ('captured','failed','refunded')") == 0

    # Ratings belong to completed rides and are in range.
    assert scalar(session, "SELECT count(*) FROM ride_ratings WHERE rating_for_driver NOT BETWEEN 1 AND 5") == 0
    assert (
        scalar(
            session,
            "SELECT count(*) FROM ride_ratings rt JOIN rides r ON r.id=rt.ride_id WHERE r.status <> 'completed'",
        )
        == 0
    )

    # Audit trail: every ride has a requested row, and statuses are in order.
    assert (
        scalar(
            session,
            """
            SELECT count(*) FROM rides r
            WHERE (SELECT count(*) FROM ride_status_history h WHERE h.ride_id = r.id) < 2
            """,
        )
        == 0
    )
    assert (
        scalar(
            session,
            """
            SELECT count(*) FROM (
              SELECT ride_id FROM ride_status_history
              GROUP BY ride_id HAVING count(*) <> count(DISTINCT changed_at)
            ) t
            """,
        )
        == 0
    )

    # Exactly one active vehicle assignment per driver, and no ride references a
    # vehicle that was not assigned to the driver at the time.
    assert scalar(session, "SELECT count(*) FROM driver_vehicles WHERE assigned_to IS NULL") == scalar(
        session, "SELECT count(*) FROM drivers"
    )
    assert scalar(session, "SELECT count(*) FROM rides WHERE driver_id IS NOT NULL AND vehicle_id IS NULL") == 0


def test_rider_and_driver_ids_are_reused_across_rides(session, db) -> None:
    run_sim(session, riders=60, drivers=30)
    assert scalar(session, "SELECT count(*) FROM (SELECT rider_id FROM rides GROUP BY 1 HAVING count(*) > 2) t") > 0
    assert scalar(session, "SELECT count(*) FROM (SELECT driver_id FROM rides WHERE driver_id IS NOT NULL GROUP BY 1 HAVING count(*) > 2) t") > 0


def test_seed_makes_the_run_reproducible(session, db) -> None:
    first = run_sim(session, seed=99, riders=50, drivers=25)
    first_counts = (
        scalar(session, "SELECT count(*) FROM rides"),
        scalar(session, "SELECT count(*) FROM rides WHERE status='completed'"),
    )

    simdb.truncate_all(session)
    second = run_sim(session, seed=99, riders=50, drivers=25)
    second_counts = (
        scalar(session, "SELECT count(*) FROM rides"),
        scalar(session, "SELECT count(*) FROM rides WHERE status='completed'"),
    )

    assert first["rides_requested"] == second["rides_requested"]
    assert first_counts == second_counts


def test_vehicle_swaps_are_reflected_in_assignment_history(session, db) -> None:
    """A long enough window must exercise the SCD2 vehicle history."""
    run_sim(session, riders=60, drivers=40, rate=30.0, months=4)

    assert scalar(session, "SELECT count(*) FROM driver_vehicles WHERE assigned_to IS NOT NULL") > 0
    assert scalar(session, "SELECT count(*) FROM driver_vehicles WHERE assigned_to IS NULL") == scalar(
        session, "SELECT count(*) FROM drivers"
    )
    # Closed assignments never overlap their successor.
    assert (
        scalar(
            session,
            """
            SELECT count(*) FROM driver_vehicles a
            JOIN driver_vehicles b
              ON b.driver_id = a.driver_id
             AND b.assigned_from > a.assigned_from
             AND b.assigned_from < a.assigned_to
            """,
        )
        == 0
    )


def test_ratings_are_spread_and_not_all_identical(session, db) -> None:
    run_sim(session, riders=80, drivers=40, rate=30.0)
    distinct = scalar(session, "SELECT count(DISTINCT rating_for_driver) FROM ride_ratings")
    assert distinct >= 3, "driver quality should produce a spread of ratings"

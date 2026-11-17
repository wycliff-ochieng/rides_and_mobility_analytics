"""The simulator must obey the rules the API enforces.

The API owns the ride state machine, the fare formula and the gateway outcome.
Backfill writes with COPY for speed, so it cannot call the async services, but
it must still produce data those services could have produced. These tests pin
that equivalence: legal lifecycles, identical fares, configured failure rates.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy import text

from app.config import settings
from app.enums import PaymentMethod, RideStatus, ensure_transition
from app.errors import InvalidTransitionError
from app.gateway import FAILURE_REASONS, authorise
from app.pricing import quote_fare
from simulator.db import SessionLocal
from simulator.engine import SimConfig, TrafficSimulator

UTC = timezone.utc


def _backfill(riders: int = 30, drivers: int = 10) -> None:
    config = SimConfig(
        riders=riders,
        drivers=drivers,
        months=1,
        bucket_minutes=120,
        locations_per_city=30,
        verbose=False,
        end=datetime(2026, 3, 1, tzinfo=UTC),
    )
    with SessionLocal() as session:
        TrafficSimulator(session, config).run()


# --------------------------------------------------------------------------- unit


def test_state_machine_rejects_illegal_steps() -> None:
    ensure_transition(RideStatus.REQUESTED, RideStatus.ACCEPTED)
    ensure_transition("in_progress", "completed")
    with pytest.raises(InvalidTransitionError):
        ensure_transition(RideStatus.REQUESTED, RideStatus.COMPLETED)
    with pytest.raises(InvalidTransitionError):
        ensure_transition(RideStatus.COMPLETED, RideStatus.CANCELLED)


def test_gateway_follows_configured_rate(monkeypatch) -> None:
    monkeypatch.setattr(settings, "payment_failure_rate", 0.0)
    assert authorise(PaymentMethod.CARD) is None

    monkeypatch.setattr(settings, "payment_failure_rate", 1.0)
    assert authorise(PaymentMethod.CASH) is None  # driver collects it
    reason = authorise(PaymentMethod.CARD)
    assert reason in FAILURE_REASONS


# --------------------------------------------------------------------------- end to end


def test_backfill_matches_api_rules(db: sa.Engine) -> None:
    _backfill()

    with db.connect() as conn:
        rides = conn.execute(
            text("SELECT id, status, updated_at FROM rides")
        ).all()
        assert rides, "backfill produced no rides"
        status_by_id = {row.id: row.status for row in rides}

        history = conn.execute(
            text(
                "SELECT ride_id, status, changed_at FROM ride_status_history "
                "ORDER BY ride_id, changed_at, id"
            )
        ).all()
        chains: dict[int, list[tuple[str, datetime]]] = {}
        for row in history:
            chains.setdefault(row.ride_id, []).append((row.status, row.changed_at))

        # Every ride's history is one legal walk from `requested`.
        for ride_id, steps in chains.items():
            assert steps[0][0] == RideStatus.REQUESTED.value, ride_id
            assert steps[-1][0] == status_by_id[ride_id], ride_id
            for (previous, at), (following, later) in zip(steps, steps[1:]):
                ensure_transition(previous, following)
                assert later >= at, f"ride {ride_id} history is out of order"

        # The audit stamp the simulator writes matches the last transition.
        last_step = {ride_id: steps[-1][1] for ride_id, steps in chains.items()}
        for row in rides:
            assert row.updated_at == last_step[row.id], row.id

        completed = conn.execute(
            text(
                "SELECT f.base_fare, f.distance_fare, f.time_fare, f.total_fare, "
                "       f.surge_multiplier, r.distance_miles, r.start_time, r.end_time, "
                "       v.make, v.model, l.city "
                "FROM fares f "
                "JOIN rides r ON r.id = f.ride_id "
                "JOIN vehicles v ON v.id = r.vehicle_id "
                "JOIN locations l ON l.id = r.pickup_location_id "
                "WHERE r.status = 'completed'"
            )
        ).all()
        assert completed, "backfill produced no completed rides"

        for row in completed:
            duration = max(0.5, (row.end_time - row.start_time).total_seconds() / 60.0)
            expected = quote_fare(
                make=row.make,
                model=row.model,
                city_name=row.city,
                distance_miles=float(row.distance_miles),
                duration_minutes=duration,
                surge_multiplier=row.surge_multiplier,
            )
            assert Decimal(row.base_fare) == expected.base_fare
            assert Decimal(row.distance_fare) == expected.distance_fare
            assert Decimal(row.time_fare) == expected.time_fare
            assert Decimal(row.total_fare) == expected.total_fare

        cash_failures = conn.execute(
            text(
                "SELECT count(*) FROM payments "
                "WHERE payment_method = 'cash' AND payment_status = 'failed'"
            )
        ).scalar_one()
        assert cash_failures == 0

        bad_reason = conn.execute(
            text(
                "SELECT count(*) FROM payments WHERE payment_status = 'failed' "
                "AND (failure_reason IS NULL OR failure_reason NOT IN :reasons)"
            ).bindparams(sa.bindparam("reasons", expanding=True)),
            {"reasons": list(FAILURE_REASONS)},
        ).scalar_one()
        assert bad_reason == 0


def test_retry_rate_comes_from_settings(db: sa.Engine, monkeypatch) -> None:
    monkeypatch.setattr(settings, "payment_failure_rate", 1.0)
    monkeypatch.setattr(settings, "payment_retry_success_rate", 1.0)
    _backfill(riders=20, drivers=8)

    with db.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT r.id, p.payment_method, p.payment_status "
                "FROM rides r JOIN payments p ON p.ride_id = r.id "
                "WHERE r.status = 'completed' AND p.payment_method <> 'cash'"
            )
        ).all()
        assert rows, "expected card/wallet payments"
        by_ride: dict[int, list[str]] = {}
        for row in rows:
            by_ride.setdefault(row.id, []).append(row.payment_status)
        for ride_id, statuses in by_ride.items():
            assert statuses.count("failed") >= 1, ride_id
            assert statuses.count("captured") == 1, ride_id

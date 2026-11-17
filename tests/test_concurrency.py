"""Concurrency tests.

These are the acceptance tests for the two hardest invariants in the system:

1. Exactly one driver can win a ride, no matter how many accept simultaneously.
2. A duplicate payment request can never cause a second charge.
"""

from __future__ import annotations

import asyncio

from httpx import AsyncClient
from sqlalchemy import text

from tests.helpers import completed_ride, create_driver, create_ride


async def test_only_one_driver_can_accept_a_ride(client: AsyncClient, db) -> None:
    ride = await create_ride(client)
    drivers = [await create_driver(client) for _ in range(12)]

    responses = await asyncio.gather(
        *(
            client.post(f"/rides/{ride['id']}/accept", json={"driver_id": d["id"]})
            for d in drivers
        )
    )

    winners = [r for r in responses if r.status_code == 200]
    losers = [r for r in responses if r.status_code != 200]

    assert len(winners) == 1, [r.status_code for r in responses]
    assert len(losers) == len(drivers) - 1
    assert all(r.status_code == 409 for r in losers), [r.text for r in losers]

    winner_driver_id = winners[0].json()["driver_id"]
    assert winners[0].json()["status"] == "accepted"

    # Exactly one driver is on a trip; the rest are still available.
    with db.begin() as conn:
        on_trip = conn.execute(
            text("SELECT count(*) FROM drivers WHERE status = 'on_trip'")
        ).scalar()
        active_rides = conn.execute(
            text("SELECT count(*) FROM rides WHERE status IN ('accepted', 'in_progress')")
        ).scalar()
        assigned_driver = conn.execute(
            text("SELECT driver_id FROM rides WHERE id = :id"), {"id": ride["id"]}
        ).scalar()
    assert on_trip == 1
    assert active_rides == 1
    assert assigned_driver == winner_driver_id


async def test_concurrent_duplicate_payments_create_one_row(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    headers = {"Idempotency-Key": "concurrent-pay-key"}
    payload = {"payment_method": "card", "tip_amount": 1.25}

    responses = await asyncio.gather(
        *(client.post(f"/rides/{ride['id']}/payment", json=payload, headers=headers) for _ in range(6))
    )

    assert all(r.status_code in (200, 201) for r in responses), [r.text for r in responses]
    payment_ids = {r.json()["id"] for r in responses}
    assert len(payment_ids) == 1

    with db.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM payments")).scalar() == 1
        statuses = conn.execute(text("SELECT payment_status FROM payments")).scalars().all()
    assert statuses == ["captured"]

"""Database-level integrity.

The API validates too, but these tests prove the *database* refuses bad data —
which is what protects the warehouse extract from the simulator or a future
service bypassing the API.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.helpers import completed_ride, create_driver, create_location, create_ride, create_rider


def _ride_deps(client_rider: dict, pickup: dict, dropoff: dict) -> dict:
    return {
        "rider": client_rider["id"],
        "pickup": pickup["id"],
        "dropoff": dropoff["id"],
    }


async def test_rating_out_of_range_is_refused_by_the_database(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO ride_ratings (ride_id, rider_id, driver_id, rating_for_driver, created_at)
                    VALUES (:ride, :rider, :driver, 6, now())
                    """
                ),
                {
                    "ride": ride["id"],
                    "rider": ride["_rider_id"],
                    "driver": ride["_driver"]["id"],
                },
            )


async def test_negative_fare_is_refused_by_the_database(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO fares (ride_id, base_fare, distance_fare, time_fare,
                                       surge_multiplier, total_fare, computed_at)
                    VALUES (:ride, -1, 0, 0, 1.0, -1, now())
                    """
                ),
                {"ride": ride["id"]},
            )


async def test_end_before_start_is_refused_by_the_database(client: AsyncClient, db) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client)
    await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})

    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE rides
                       SET status = 'in_progress',
                           start_time = now(),
                           end_time = now() - interval '1 hour'
                     WHERE id = :ride
                    """
                ),
                {"ride": ride["id"]},
            )


async def test_a_driver_cannot_hold_two_active_rides(client: AsyncClient, db) -> None:
    first = await create_ride(client)
    driver = await create_driver(client)
    await client.post(f"/rides/{first['id']}/accept", json={"driver_id": driver["id"]})

    rider = await create_rider(client)
    pickup = await create_location(client)
    dropoff = await create_location(client)

    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO rides (rider_id, driver_id, vehicle_id, pickup_location_id,
                                       dropoff_location_id, requested_at, status)
                    VALUES (:rider, :driver, :vehicle, :pickup, :dropoff, now(), 'accepted')
                    """
                ),
                {
                    "rider": rider["id"],
                    "driver": driver["id"],
                    "vehicle": driver["vehicle_id"],
                    "pickup": pickup["id"],
                    "dropoff": dropoff["id"],
                },
            )


async def test_a_driver_cannot_have_two_active_vehicles(client: AsyncClient, db) -> None:
    driver = await create_driver(client, online=False)

    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            second_vehicle = conn.execute(
                text(
                    """
                    INSERT INTO vehicles (make, model, year, color, license_plate)
                    VALUES ('Ford', 'Explorer', 2020, 'Blue', 'DUP001') RETURNING id
                    """
                )
            ).scalar()
            conn.execute(
                text(
                    """
                    INSERT INTO driver_vehicles (driver_id, vehicle_id, assigned_from)
                    VALUES (:driver, :vehicle, now())
                    """
                ),
                {"driver": driver["id"], "vehicle": second_vehicle},
            )


async def test_a_ride_cannot_have_two_fares(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO fares (ride_id, base_fare, distance_fare, time_fare,
                                       surge_multiplier, total_fare, computed_at)
                    VALUES (:ride, 1, 1, 1, 1.0, 3, now())
                    """
                ),
                {"ride": ride["id"]},
            )


async def test_idempotency_keys_are_unique_at_the_database(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    await client.post(
        f"/rides/{ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": 0},
        headers={"Idempotency-Key": "unique-key-01"},
    )

    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO payments (ride_id, amount, tip_amount, payment_method,
                                          payment_status, transaction_time, idempotency_key)
                    VALUES (:ride, 10, 0, 'card', 'captured', now(), 'unique-key-01')
                    """
                ),
                {"ride": ride["id"]},
            )


async def test_completed_ride_requires_a_driver_and_vehicle(client: AsyncClient, db) -> None:
    rider = await create_rider(client)
    pickup = await create_location(client)
    dropoff = await create_location(client)

    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO rides (rider_id, pickup_location_id, dropoff_location_id,
                                       requested_at, start_time, end_time, status)
                    VALUES (:rider, :pickup, :dropoff, now(), now(), now(), 'completed')
                    """
                ),
                {"rider": rider["id"], "pickup": pickup["id"], "dropoff": dropoff["id"]},
            )

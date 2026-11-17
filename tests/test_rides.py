from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import text

from tests.helpers import completed_ride, create_driver, create_location, create_ride, create_rider


async def test_request_ride_creates_estimate_and_history(client: AsyncClient) -> None:
    ride = await create_ride(client)

    assert ride["status"] == "requested"
    assert ride["driver_id"] is None
    assert ride["accepted_at"] is None
    assert ride["fare"]["total_fare"] > 0
    assert ride["fare"]["surge_multiplier"] >= 1.0
    assert [h["status"] for h in ride["status_history"]] == ["requested"]
    assert ride["pickup"]["city"] == "New York"
    assert ride["distance_miles"] > 0


async def test_pickup_and_dropoff_must_differ(client: AsyncClient) -> None:
    rider = await create_rider(client)
    point = await create_location(client)
    response = await client.post(
        "/rides",
        json={
            "rider_id": rider["id"],
            "pickup_location_id": point["id"],
            "dropoff_location_id": point["id"],
        },
    )
    assert response.status_code == 422


async def test_full_lifecycle(client: AsyncClient) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client)
    ride_id = ride["id"]

    accepted = await client.post(f"/rides/{ride_id}/accept", json={"driver_id": driver["id"]})
    assert accepted.status_code == 200, accepted.text
    accepted_body = accepted.json()
    assert accepted_body["status"] == "accepted"
    assert accepted_body["driver_id"] == driver["id"]
    assert accepted_body["vehicle_id"] == driver["vehicle_id"]
    assert accepted_body["accepted_at"] is not None

    driver_after_accept = (await client.get(f"/drivers/{driver['id']}")).json()
    assert driver_after_accept["status"] == "on_trip"

    started = await client.post(f"/rides/{ride_id}/start", json={})
    assert started.status_code == 200
    assert started.json()["status"] == "in_progress"
    assert started.json()["start_time"] is not None

    completed = await client.post(f"/rides/{ride_id}/complete", json={"distance_miles": 6.5})
    assert completed.status_code == 200
    body = completed.json()
    assert body["status"] == "completed"
    assert body["end_time"] is not None
    assert body["distance_miles"] == 6.5
    assert [h["status"] for h in body["status_history"]] == [
        "requested",
        "accepted",
        "in_progress",
        "completed",
    ]
    assert body["fare"]["total_fare"] > 0

    driver_after = (await client.get(f"/drivers/{driver['id']}")).json()
    assert driver_after["status"] == "available"

    listed = await client.get("/rides", params={"status": "completed"})
    assert listed.status_code == 200
    assert listed.json()["total"] == 1


async def test_vehicle_used_is_frozen_at_acceptance(client: AsyncClient) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client)
    accepted = await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})
    assert accepted.status_code == 200
    original_vehicle = accepted.json()["vehicle_id"]

    swapped = await client.post(
        f"/drivers/{driver['id']}/vehicles",
        json={
            "new_vehicle": {
                "make": "BMW",
                "model": "3 Series",
                "year": 2024,
                "color": "Black",
                "license_plate": "SWAP001",
            }
        },
    )
    assert swapped.status_code == 201
    assert swapped.json()["vehicle_id"] != original_vehicle

    after = (await client.get(f"/rides/{ride['id']}")).json()
    assert after["vehicle_id"] == original_vehicle

    detail = (await client.get(f"/drivers/{driver['id']}")).json()
    assert detail["current_vehicle"]["id"] == swapped.json()["vehicle_id"]


async def test_illegal_transitions_return_409(client: AsyncClient) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client)
    ride_id = ride["id"]

    # Cannot start before acceptance.
    early_start = await client.post(f"/rides/{ride_id}/start", json={})
    assert early_start.status_code == 409
    assert early_start.json()["error"]["code"] == "invalid_transition"

    # Cannot complete before acceptance.
    early_complete = await client.post(f"/rides/{ride_id}/complete", json={})
    assert early_complete.status_code == 409

    await client.post(f"/rides/{ride_id}/accept", json={"driver_id": driver["id"]})

    # Cannot accept twice.
    reaccept = await client.post(f"/rides/{ride_id}/accept", json={"driver_id": driver["id"]})
    assert reaccept.status_code == 409

    await client.post(f"/rides/{ride_id}/start", json={})
    await client.post(f"/rides/{ride_id}/complete", json={"distance_miles": 2})

    # Terminal states are terminal.
    cancel_after_complete = await client.post(
        f"/rides/{ride_id}/cancel",
        json={"cancelled_by": "rider", "cancel_reason": "too late"},
    )
    assert cancel_after_complete.status_code == 409

    rate_payload = {"rider_id": ride["rider_id"], "rating_for_driver": 5}
    assert (await client.post(f"/rides/{ride_id}/rating", json=rate_payload)).status_code == 201
    again = await client.post(f"/rides/{ride_id}/rating", json=rate_payload)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "rating_exists"


async def test_cancel_before_accept_frees_the_rider(client: AsyncClient) -> None:
    ride = await create_ride(client)
    cancelled = await client.post(
        f"/rides/{ride['id']}/cancel",
        json={"cancelled_by": "rider", "cancel_reason": "changed my mind"},
    )
    assert cancelled.status_code == 200
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["cancelled_by"] == "rider"
    assert body["cancel_reason"] == "changed my mind"

    # The rider can immediately request another ride.
    again = await create_ride(client, rider_id=ride["rider_id"])
    assert again["status"] == "requested"


async def test_cancel_after_accept_releases_the_driver(client: AsyncClient) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client)
    await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})

    cancelled = await client.post(
        f"/rides/{ride['id']}/cancel",
        json={"cancelled_by": "driver", "cancel_reason": "flat tyre"},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled_by"] == "driver"

    driver_after = (await client.get(f"/drivers/{driver['id']}")).json()
    assert driver_after["status"] == "available"


async def test_rider_cannot_have_two_open_rides(client: AsyncClient) -> None:
    ride = await create_ride(client)
    pickup = await create_location(client)
    dropoff = await create_location(client)

    second = await client.post(
        "/rides",
        json={
            "rider_id": ride["rider_id"],
            "pickup_location_id": pickup["id"],
            "dropoff_location_id": dropoff["id"],
        },
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "rider_has_open_ride"


async def test_offline_driver_cannot_accept(client: AsyncClient) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client, online=False)

    response = await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "driver_not_available"


async def test_driver_without_vehicle_cannot_accept(client: AsyncClient) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client, with_vehicle=False)

    response = await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "driver_has_no_vehicle"


async def test_busy_driver_cannot_take_a_second_ride(client: AsyncClient) -> None:
    first_ride = await create_ride(client)
    driver = await create_driver(client)
    accepted = await client.post(
        f"/rides/{first_ride['id']}/accept", json={"driver_id": driver["id"]}
    )
    assert accepted.status_code == 200

    second_ride = await create_ride(client)
    response = await client.post(
        f"/rides/{second_ride['id']}/accept", json={"driver_id": driver["id"]}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "driver_not_available"


async def test_expired_request_cannot_be_accepted(client: AsyncClient, db) -> None:
    ride = await create_ride(client)
    driver = await create_driver(client)

    with db.begin() as conn:
        conn.execute(
            text("UPDATE rides SET requested_at = now() - interval '2 hours' WHERE id = :id"),
            {"id": ride["id"]},
        )

    response = await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ride_expired"


async def test_unknown_ride_is_404(client: AsyncClient) -> None:
    assert (await client.get("/rides/123456")).status_code == 404


async def test_completed_ride_feeds_driver_earnings(client: AsyncClient) -> None:
    ride = await completed_ride(client, distance_miles=8.0)
    driver_id = ride["_driver"]["id"]

    payment = await client.post(
        f"/rides/{ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": 3.5},
        headers={"Idempotency-Key": "earnings-key-0001"},
    )
    assert payment.status_code == 201, payment.text

    earnings = (await client.get(f"/drivers/{driver_id}/earnings")).json()
    assert earnings["rides_completed"] == 1
    assert earnings["tips"] == 3.5
    # ``gross_fare`` is fare revenue only; tips are reported separately.
    assert earnings["gross_fare"] == round(ride["fare"]["total_fare"] - 3.5, 2)
    assert earnings["platform_fee"] == round(earnings["gross_fare"] * 0.20, 2)
    assert earnings["net_earnings"] == round(
        earnings["gross_fare"] - earnings["platform_fee"] + earnings["tips"], 2
    )


async def test_rider_history_aggregates(client: AsyncClient) -> None:
    ride = await completed_ride(client)
    rider_id = ride["_rider_id"]

    history = (await client.get(f"/riders/{rider_id}/rides")).json()
    assert history["rides_total"] == 1
    assert history["rides_completed"] == 1
    assert history["rides_cancelled"] == 0
    assert len(history["items"]) == 1
    assert history["items"][0]["total_fare"] > 0


async def test_rating_written_by_someone_else_is_forbidden(client: AsyncClient) -> None:
    ride = await completed_ride(client)
    other_rider = await create_rider(client)

    response = await client.post(
        f"/rides/{ride['id']}/rating",
        json={"rider_id": other_rider["id"], "rating_for_driver": 4},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "rider_mismatch"


async def test_rating_out_of_range_is_rejected_by_the_schema(client: AsyncClient) -> None:
    ride = await completed_ride(client)
    response = await client.post(
        f"/rides/{ride['id']}/rating",
        json={"rider_id": ride["_rider_id"], "rating_for_driver": 6},
    )
    assert response.status_code == 422

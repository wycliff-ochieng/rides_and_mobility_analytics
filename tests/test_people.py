from __future__ import annotations

from httpx import AsyncClient

from tests.helpers import create_driver, create_rider, uniq


async def test_create_rider_and_reject_duplicates(client: AsyncClient) -> None:
    payload = {"name": "Ada", "email": "ada@example.com", "phone": "+15551230001"}
    created = await client.post("/riders", json=payload)
    assert created.status_code == 201
    rider = created.json()
    assert rider["email"] == "ada@example.com"

    same_email = await client.post(
        "/riders", json={**payload, "phone": "+15551230002"}
    )
    assert same_email.status_code == 409
    assert same_email.json()["error"]["code"] == "rider_exists"

    same_phone = await client.post(
        "/riders", json={**payload, "email": "other@example.com"}
    )
    assert same_phone.status_code == 409

    assert (await client.get(f"/riders/{rider['id']}")).status_code == 200
    assert (await client.get("/riders/999999")).status_code == 404


async def test_rider_email_is_normalised(client: AsyncClient) -> None:
    created = await client.post(
        "/riders", json={"name": "Bo", "email": "Bo@Example.COM", "phone": "+15551230003"}
    )
    assert created.status_code == 201
    assert created.json()["email"] == "bo@example.com"


async def test_invalid_rider_payload_is_422(client: AsyncClient) -> None:
    response = await client.post("/riders", json={"name": "No Email"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_driver_onboarding_and_duplicate_licence(client: AsyncClient) -> None:
    licence = uniq("LIC").upper()
    first = await client.post("/drivers", json={"name": "Sam", "license_number": licence})
    assert first.status_code == 201
    assert first.json()["status"] == "offline"

    second = await client.post("/drivers", json={"name": "Copy", "license_number": licence.lower()})
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "driver_exists"


async def test_driver_cannot_go_online_without_a_location(client: AsyncClient) -> None:
    driver = await client.post(
        "/drivers", json={"name": "NoLoc", "license_number": uniq("LIC").upper()}
    )
    driver_id = driver.json()["id"]
    response = await client.post(f"/drivers/{driver_id}/status", json={"status": "online"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "driver_location_unknown"


async def test_vehicle_switch_closes_previous_assignment(client: AsyncClient) -> None:
    driver = await create_driver(client, online=False)
    driver_id = driver["id"]
    first_vehicle = driver["vehicle_id"]

    switched = await client.post(
        f"/drivers/{driver_id}/vehicles",
        json={
            "new_vehicle": {
                "make": "Tesla",
                "model": "Model 3",
                "year": 2023,
                "color": "White",
                "license_plate": uniq("TSL").upper()[:16],
            }
        },
    )
    assert switched.status_code == 201
    new_vehicle = switched.json()["vehicle_id"]
    assert new_vehicle != first_vehicle

    history = await client.get(f"/drivers/{driver_id}/vehicles")
    assert history.status_code == 200
    rows = history.json()
    assert len(rows) == 2

    active = [r for r in rows if r["assigned_to"] is None]
    assert len(active) == 1
    assert active[0]["vehicle_id"] == new_vehicle
    closed = next(r for r in rows if r["vehicle_id"] == first_vehicle)
    assert closed["assigned_to"] is not None

    detail = (await client.get(f"/drivers/{driver_id}")).json()
    assert detail["current_vehicle"]["id"] == new_vehicle
    assert detail["current_vehicle"]["tier"] == "premium"


async def test_assigning_the_same_vehicle_twice_is_a_noop(client: AsyncClient) -> None:
    driver = await create_driver(client, online=False)
    again = await client.post(
        f"/drivers/{driver['id']}/vehicles", json={"vehicle_id": driver["vehicle_id"]}
    )
    assert again.status_code == 201
    rows = (await client.get(f"/drivers/{driver['id']}/vehicles")).json()
    assert len(rows) == 1
    assert rows[0]["assigned_to"] is None


async def test_vehicle_assignment_requires_exactly_one_source(client: AsyncClient) -> None:
    driver = await create_driver(client, online=False)
    neither = await client.post(f"/drivers/{driver['id']}/vehicles", json={})
    assert neither.status_code == 422


async def test_unknown_city_is_rejected_on_ping(client: AsyncClient) -> None:
    driver = await client.post(
        "/drivers", json={"name": "Geo", "license_number": uniq("LIC").upper()}
    )
    driver_id = driver.json()["id"]
    response = await client.post(
        f"/drivers/{driver_id}/location", json={"latitude": 1.0, "longitude": 2.0, "city": "Atlantis"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_city"


async def test_driver_status_is_idempotent(client: AsyncClient) -> None:
    driver = await create_driver(client, online=True)
    again = await client.post(f"/drivers/{driver['id']}/status", json={"status": "online"})
    assert again.status_code == 200
    assert again.json()["status"] == "available"

    offline = await client.post(f"/drivers/{driver['id']}/status", json={"status": "offline"})
    assert offline.status_code == 200
    assert offline.json()["status"] == "offline"


async def test_driver_list_filters_by_status(client: AsyncClient) -> None:
    online = await create_driver(client, online=True)
    await create_driver(client, online=False)

    available = await client.get("/drivers", params={"status": "available"})
    assert available.status_code == 200
    ids = [d["id"] for d in available.json()]
    assert online["id"] in ids
    assert all(d["status"] == "available" for d in available.json())


async def test_earnings_are_zero_for_a_new_driver(client: AsyncClient) -> None:
    driver = await create_driver(client, online=False)
    earnings = (await client.get(f"/drivers/{driver['id']}/earnings")).json()
    assert earnings["rides_completed"] == 0
    assert earnings["gross_fare"] == 0
    assert earnings["net_earnings"] == 0


async def test_rider_history_is_empty_for_new_rider(client: AsyncClient) -> None:
    rider = await create_rider(client)
    history = (await client.get(f"/riders/{rider['id']}/rides")).json()
    assert history["rides_total"] == 0
    assert history["items"] == []

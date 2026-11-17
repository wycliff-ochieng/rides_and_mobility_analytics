"""Helpers that drive the public API to build test fixtures."""

from __future__ import annotations

import itertools

from httpx import AsyncClient

from app.cities import CITIES

_counter = itertools.count(1)


def uniq(prefix: str) -> str:
    n = next(_counter)
    return f"{prefix}-{n}-{n * 7919 % 999983}"


async def create_rider(client: AsyncClient, name: str = "Test Rider") -> dict:
    response = await client.post(
        "/riders",
        json={
            "name": name,
            "email": f"{uniq('rider')}@example.com",
            "phone": f"+1555{next(_counter):07d}",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_location(client: AsyncClient, city: str = "New York") -> dict:
    anchor = CITIES[city]
    n = next(_counter)
    response = await client.post(
        "/locations",
        json={
            "address_line": f"{100 + n} {anchor.name} Ave #{n}",
            "city": anchor.name,
            "state": anchor.state,
            "zip_code": anchor.zip_codes[n % len(anchor.zip_codes)],
            "latitude": round(anchor.latitude + (n % 40) * 0.0015, 6),
            "longitude": round(anchor.longitude + (n % 37) * 0.0015, 6),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def create_driver(
    client: AsyncClient,
    *,
    city: str = "New York",
    online: bool = True,
    with_vehicle: bool = True,
    make: str = "Toyota",
    model: str = "Camry",
) -> dict:
    response = await client.post(
        "/drivers", json={"name": f"Driver {uniq('d')}", "license_number": uniq("LIC").upper()}
    )
    assert response.status_code == 201, response.text
    driver = response.json()

    vehicle_id = None
    if with_vehicle:
        assigned = await client.post(
            f"/drivers/{driver['id']}/vehicles",
            json={
                "new_vehicle": {
                    "make": make,
                    "model": model,
                    "year": 2021,
                    "color": "Silver",
                    "license_plate": uniq("PL").upper()[:16],
                }
            },
        )
        assert assigned.status_code == 201, assigned.text
        vehicle_id = assigned.json()["vehicle_id"]

    anchor = CITIES[city]
    pinged = await client.post(
        f"/drivers/{driver['id']}/location",
        json={"latitude": anchor.latitude, "longitude": anchor.longitude, "city": anchor.name},
    )
    assert pinged.status_code == 202, pinged.text

    if online:
        online_response = await client.post(
            f"/drivers/{driver['id']}/status", json={"status": "online"}
        )
        assert online_response.status_code == 200, online_response.text

    return {"id": driver["id"], "vehicle_id": vehicle_id, "city": city}


async def create_ride(
    client: AsyncClient, *, city: str = "New York", rider_id: int | None = None
) -> dict:
    rider = {"id": rider_id} if rider_id else await create_rider(client)
    pickup = await create_location(client, city)
    dropoff = await create_location(client, city)
    response = await client.post(
        "/rides",
        json={
            "rider_id": rider["id"],
            "pickup_location_id": pickup["id"],
            "dropoff_location_id": dropoff["id"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def completed_ride(
    client: AsyncClient,
    *,
    city: str = "New York",
    make: str = "Toyota",
    model: str = "Camry",
    distance_miles: float = 4.2,
) -> dict:
    ride = await create_ride(client, city=city)
    driver = await create_driver(client, city=city, make=make, model=model)

    accepted = await client.post(f"/rides/{ride['id']}/accept", json={"driver_id": driver["id"]})
    assert accepted.status_code == 200, accepted.text
    started = await client.post(f"/rides/{ride['id']}/start", json={})
    assert started.status_code == 200, started.text
    finished = await client.post(
        f"/rides/{ride['id']}/complete", json={"distance_miles": distance_miles}
    )
    assert finished.status_code == 200, finished.text

    result = finished.json()
    result["_driver"] = driver
    result["_rider_id"] = ride["rider_id"]
    return result


def auth_headers(key: str) -> dict[str, str]:
    return {"Idempotency-Key": key}

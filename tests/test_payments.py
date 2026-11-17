from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import text

from app.config import settings
from tests.helpers import completed_ride, create_ride


async def test_payment_captures_the_fare(client: AsyncClient, db) -> None:
    ride = await completed_ride(client, distance_miles=5.0)
    response = await client.post(
        f"/rides/{ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": 2.0},
        headers={"Idempotency-Key": "pay-key-0001"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["payment_status"] == "captured"
    assert body["payment_method"] == "card"
    assert body["amount"] == round(ride["fare"]["total_fare"], 2)
    assert body["tip_amount"] == 2.0

    with db.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM payments")).scalar() == 1


async def test_replaying_the_same_key_returns_the_same_payment(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    payload = {"payment_method": "wallet", "tip_amount": 0}
    headers = {"Idempotency-Key": "idem-key-abc"}

    first = await client.post(f"/rides/{ride['id']}/payment", json=payload, headers=headers)
    assert first.status_code == 201

    second = await client.post(f"/rides/{ride['id']}/payment", json=payload, headers=headers)
    assert second.status_code == 200
    assert second.headers.get("idempotent-replayed") == "true"
    assert second.json()["id"] == first.json()["id"]

    with db.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM payments")).scalar() == 1


async def test_new_key_creates_a_second_attempt(client: AsyncClient, db) -> None:
    ride = await completed_ride(client)
    payload = {"payment_method": "card", "tip_amount": 0}

    first = await client.post(
        f"/rides/{ride['id']}/payment", json=payload, headers={"Idempotency-Key": "key-one-001"}
    )
    second = await client.post(
        f"/rides/{ride['id']}/payment", json=payload, headers={"Idempotency-Key": "key-two-002"}
    )
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]

    with db.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM payments")).scalar() == 2


async def test_key_reuse_across_rides_is_rejected(client: AsyncClient) -> None:
    first_ride = await completed_ride(client)
    second_ride = await completed_ride(client)
    headers = {"Idempotency-Key": "shared-key-01"}

    first = await client.post(
        f"/rides/{first_ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": 0},
        headers=headers,
    )
    assert first.status_code == 201

    reused = await client.post(
        f"/rides/{second_ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": 0},
        headers=headers,
    )
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "idempotency_key_reused"


async def test_payment_requires_a_completed_ride(client: AsyncClient) -> None:
    ride = await create_ride(client)
    response = await client.post(
        f"/rides/{ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": 0},
        headers={"Idempotency-Key": "early-payment-1"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ride_not_completed"


async def test_missing_idempotency_key_is_rejected(client: AsyncClient) -> None:
    ride = await completed_ride(client)
    response = await client.post(
        f"/rides/{ride['id']}/payment", json={"payment_method": "card", "tip_amount": 0}
    )
    assert response.status_code == 422


async def test_gateway_failure_is_persisted_and_retry_succeeds(
    client: AsyncClient, db, monkeypatch
) -> None:
    ride = await completed_ride(client)
    payload = {"payment_method": "card", "tip_amount": 0}

    monkeypatch.setattr(settings, "payment_failure_rate", 1.0)
    declined = await client.post(
        f"/rides/{ride['id']}/payment", json=payload, headers={"Idempotency-Key": "fail-key-01"}
    )
    assert declined.status_code == 402
    error = declined.json()["error"]
    assert error["code"] == "payment_failed"
    assert error["details"]["retryable"] is True
    assert error["details"]["failure_reason"]

    with db.begin() as conn:
        reasons = conn.execute(text("SELECT payment_status FROM payments")).scalars().all()
    assert reasons == ["failed"]

    # Retrying with a new key (the documented retry path) succeeds.
    monkeypatch.setattr(settings, "payment_failure_rate", 0.0)
    retried = await client.post(
        f"/rides/{ride['id']}/payment", json=payload, headers={"Idempotency-Key": "retry-key-01"}
    )
    assert retried.status_code == 201
    assert retried.json()["payment_status"] == "captured"

    with db.begin() as conn:
        statuses = conn.execute(
            text("SELECT payment_status FROM payments ORDER BY id")
        ).scalars().all()
    assert statuses == ["failed", "captured"]


async def test_cash_payments_never_fail(client: AsyncClient, monkeypatch) -> None:
    ride = await completed_ride(client)
    monkeypatch.setattr(settings, "payment_failure_rate", 1.0)
    response = await client.post(
        f"/rides/{ride['id']}/payment",
        json={"payment_method": "cash", "tip_amount": 0},
        headers={"Idempotency-Key": "cash-key-01"},
    )
    assert response.status_code == 201
    assert response.json()["payment_status"] == "captured"


async def test_tip_must_be_non_negative(client: AsyncClient) -> None:
    ride = await completed_ride(client)
    response = await client.post(
        f"/rides/{ride['id']}/payment",
        json={"payment_method": "card", "tip_amount": -5},
        headers={"Idempotency-Key": "negative-tip-1"},
    )
    assert response.status_code == 422

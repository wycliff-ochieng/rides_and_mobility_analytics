"""Ride endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.enums import RideStatus
from app.schemas import (
    PaymentCreate,
    PaymentOut,
    RatingCreate,
    RideAccept,
    RideCancel,
    RideComplete,
    RideCreate,
    RideListOut,
    RideOut,
    RideRatingOut,
    RideStart,
)
from app.services import payments, rides

router = APIRouter(prefix="/rides", tags=["rides"])


@router.post("", response_model=RideOut, status_code=status.HTTP_201_CREATED)
async def request_ride(payload: RideCreate, session: AsyncSession = Depends(get_session)) -> RideOut:
    """Request a ride. Returns the fare estimate and the ride in `requested`."""
    return await rides.request_ride(
        session,
        rider_id=payload.rider_id,
        pickup_location_id=payload.pickup_location_id,
        dropoff_location_id=payload.dropoff_location_id,
    )


@router.get("", response_model=RideListOut)
async def list_rides(
    ride_status: RideStatus | None = Query(None, alias="status"),
    rider_id: int | None = Query(None),
    driver_id: int | None = Query(None),
    city: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> RideListOut:
    return await rides.list_rides(
        session,
        status=ride_status,
        rider_id=rider_id,
        driver_id=driver_id,
        city=city,
        limit=limit,
        offset=offset,
    )


@router.get("/{ride_id}", response_model=RideOut)
async def get_ride(ride_id: int, session: AsyncSession = Depends(get_session)) -> RideOut:
    return await rides.get_ride(session, ride_id)


@router.post("/{ride_id}/accept", response_model=RideOut)
async def accept_ride(
    ride_id: int, payload: RideAccept, session: AsyncSession = Depends(get_session)
) -> RideOut:
    """A driver accepts a requested ride.

    Concurrency-safe: the ride row is locked with ``FOR UPDATE SKIP LOCKED``, so
    when several drivers race for the same ride exactly one wins and the rest
    get 409.
    """
    return await rides.accept_ride(session, ride_id, payload.driver_id)


@router.post("/{ride_id}/start", response_model=RideOut)
async def start_ride(
    ride_id: int, payload: RideStart | None = None, session: AsyncSession = Depends(get_session)
) -> RideOut:
    return await rides.start_ride(session, ride_id)


@router.post("/{ride_id}/complete", response_model=RideOut)
async def complete_ride(
    ride_id: int,
    payload: RideComplete | None = None,
    session: AsyncSession = Depends(get_session),
) -> RideOut:
    """Complete the ride, metering distance and finalizing the fare."""
    distance = payload.distance_miles if payload else None
    return await rides.complete_ride(session, ride_id, distance)


@router.post("/{ride_id}/cancel", response_model=RideOut)
async def cancel_ride(
    ride_id: int, payload: RideCancel, session: AsyncSession = Depends(get_session)
) -> RideOut:
    return await rides.cancel_ride(
        session, ride_id, cancelled_by=payload.cancelled_by, reason=payload.cancel_reason
    )


@router.post(
    "/{ride_id}/payment",
    response_model=PaymentOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {"description": "Replayed request: the original payment is returned"},
        402: {"description": "Gateway declined the charge (persisted as a failed attempt)"},
    },
)
async def create_payment(
    ride_id: int,
    payload: PaymentCreate,
    response: Response,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=80),
    session: AsyncSession = Depends(get_session),
) -> PaymentOut:
    """Charge a completed ride.

    Send a unique ``Idempotency-Key`` per charge. Replaying the same key returns
    the stored payment (200) without charging again, even under concurrency.
    """
    payment, replayed = await payments.pay_ride(
        session,
        ride_id,
        payment_method=payload.payment_method,
        tip_amount=payload.tip_amount,
        idempotency_key=idempotency_key,
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
        response.headers["idempotent-replayed"] = "true"
    return payment


@router.post(
    "/{ride_id}/rating", response_model=RideRatingOut, status_code=status.HTTP_201_CREATED
)
async def rate_ride(
    ride_id: int, payload: RatingCreate, session: AsyncSession = Depends(get_session)
) -> RideRatingOut:
    """Rate the driver for a completed ride. One rating per ride."""
    return await payments.rate_ride(
        session, ride_id, rider_id=payload.rider_id, rating_for_driver=payload.rating_for_driver
    )

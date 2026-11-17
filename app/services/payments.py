"""Payments and ratings.

The gateway is simulated: card/wallet charges fail with a configurable
probability (3% by default). A failure is still persisted as a ``failed``
payment attempt so the retry path and failure analytics are real. Retrying is a
new request with a **new** idempotency key; replaying the *same* key always
returns the original attempt, whatever its outcome.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import PaymentMethod, PaymentStatus, RideStatus
from app.errors import ConflictError, DomainError, ForbiddenError, NotFoundError, UnprocessableError
from app.gateway import authorise
from app.models import Payment, Ride, RideRating
from app.schemas import PaymentOut, RideRatingOut
from app.services.rides import _lock_ride, _load_ride
from app.services.serializers import payment_to_out

TWO_PLACES = Decimal("0.01")


class PaymentFailedError(DomainError):
    """The gateway rejected the charge. The failed attempt is persisted."""

    status_code = 402
    code = "payment_failed"


async def _existing_payment(session: AsyncSession, key: str) -> Payment | None:
    return await session.scalar(select(Payment).where(Payment.idempotency_key == key))


async def pay_ride(
    session: AsyncSession,
    ride_id: int,
    *,
    payment_method: PaymentMethod,
    tip_amount: float,
    idempotency_key: str,
) -> tuple[PaymentOut, bool]:
    """Charge a completed ride. Returns ``(payment, replayed)``."""
    existing = await _existing_payment(session, idempotency_key)
    if existing is not None:
        if existing.ride_id != ride_id:
            raise ConflictError(
                "idempotency key was already used for a different ride",
                code="idempotency_key_reused",
            )
        return payment_to_out(existing), True

    # Blocking lock (no SKIP LOCKED): concurrent replays queue, then the unique
    # index decides the winner and the loser replays the stored attempt.
    ride = await _lock_ride(session, ride_id, skip_locked=False)
    if ride.status != RideStatus.COMPLETED:
        raise ConflictError(
            f"ride must be completed before payment (is '{ride.status.value}')",
            code="ride_not_completed",
        )

    fare = ride.fare
    if fare is None:
        raise UnprocessableError("ride has no fare", code="fare_missing")

    amount = Decimal(fare.total_fare).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    tip = Decimal(str(tip_amount or 0)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    # Cash is collected by the driver: it never fails at the gateway.
    failure_reason = authorise(payment_method)
    failed = failure_reason is not None
    payment = Payment(
        ride_id=ride.id,
        amount=amount,
        tip_amount=tip,
        payment_method=payment_method,
        payment_status=PaymentStatus.FAILED if failed else PaymentStatus.CAPTURED,
        transaction_time=ride.end_time or ride.requested_at,
        idempotency_key=idempotency_key,
        failure_reason=failure_reason,
    )
    session.add(payment)
    try:
        await session.flush()
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raced = await _existing_payment(session, idempotency_key)
        if raced is None:
            raise
        if raced.ride_id != ride_id:
            raise ConflictError(
                "idempotency key was already used for a different ride",
                code="idempotency_key_reused",
            ) from None
        return payment_to_out(raced), True

    if failed:
        raise PaymentFailedError(
            "payment was declined by the gateway; retry with a new Idempotency-Key",
            details={
                "payment_id": payment.id,
                "failure_reason": payment.failure_reason,
                "amount": float(amount),
                "retryable": True,
            },
        )

    return payment_to_out(payment), False


async def rate_ride(
    session: AsyncSession, ride_id: int, *, rider_id: int, rating_for_driver: int
) -> RideRatingOut:
    ride = await _lock_ride(session, ride_id)
    if ride.status != RideStatus.COMPLETED:
        raise ConflictError("only completed rides can be rated", code="ride_not_completed")
    if ride.rider_id != rider_id:
        raise ForbiddenError("rider did not take this ride", code="rider_mismatch")
    if ride.driver_id is None:
        raise ConflictError("ride has no driver to rate", code="no_driver")

    existing = await session.scalar(select(RideRating).where(RideRating.ride_id == ride_id))
    if existing is not None:
        raise ConflictError("this ride has already been rated", code="rating_exists")

    rating = RideRating(
        ride_id=ride.id,
        rider_id=rider_id,
        driver_id=ride.driver_id,
        rating_for_driver=rating_for_driver,
        created_at=_now_like(ride),
    )
    session.add(rating)
    try:
        await session.flush()
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("this ride has already been rated", code="rating_exists") from exc

    return RideRatingOut.model_validate(rating)


def _now_like(ride: Ride) -> datetime:
    now = datetime.now(timezone.utc)
    # A rating may arrive long after the trip; never timestamp it before the ride.
    end = ride.end_time or ride.requested_at
    return max(now, end)


async def get_payment(session: AsyncSession, idempotency_key: str) -> PaymentOut:
    payment = await _existing_payment(session, idempotency_key)
    if payment is None:
        raise NotFoundError("payment not found")
    return payment_to_out(payment)


__all__ = ["PaymentFailedError", "pay_ride", "rate_ride", "get_payment", "_load_ride"]

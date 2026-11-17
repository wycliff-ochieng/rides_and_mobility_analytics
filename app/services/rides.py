"""Ride lifecycle: request, accept, start, complete, cancel.

Concurrency model
-----------------
Every state change takes a row lock on the ride (``SELECT ... FOR UPDATE``)
before reading its status, so the state machine is evaluated against the latest
committed state and two drivers can never accept the same ride:

* ``accept`` uses ``SKIP LOCKED``: the loser is rejected immediately (409)
  instead of queueing behind the winner.
* ``payment`` uses a blocking lock and then relies on the unique
  ``idempotency_key``, so a concurrent replay returns the original payment.

Locks are always taken ride-then-driver, which is the only ordering used in the
codebase, so no deadlock cycle can form.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.enums import ACTIVE_RIDE_STATUSES, CancelledBy, DriverStatus, RideStatus, ensure_transition
from app.errors import ConflictError, NotFoundError, UnprocessableError
from app.models import Driver, DriverVehicle, Fare, Location, Ride, RideStatusHistory, Rider, Vehicle
from app.pricing import estimate_duration_minutes, quote_default_fare, quote_fare, road_distance_miles
from app.schemas import RideListOut, RideOut
from app.services.serializers import ride_to_list_item, ride_to_out
from app.surge import get_surge_multiplier


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _load_ride(session: AsyncSession, ride_id: int) -> Ride:
    ride = (
        await session.execute(
            select(Ride).where(Ride.id == ride_id).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if ride is None:
        raise NotFoundError(f"ride {ride_id} not found")
    return ride


async def _lock_ride(session: AsyncSession, ride_id: int, *, skip_locked: bool = True) -> Ride:
    stmt = select(Ride).where(Ride.id == ride_id).with_for_update(skip_locked=skip_locked)
    ride = (await session.execute(stmt)).scalar_one_or_none()
    if ride is not None:
        return ride
    if await session.scalar(select(Ride.id).where(Ride.id == ride_id)) is None:
        raise NotFoundError(f"ride {ride_id} not found")
    raise ConflictError(
        "ride is being modified by another request; retry", code="ride_busy"
    )


def _assert_transition(ride: Ride, target: RideStatus) -> None:
    ensure_transition(ride.status, target)


def _add_history(session: AsyncSession, ride: Ride, status: RideStatus, at: datetime) -> None:
    session.add(RideStatusHistory(ride_id=ride.id, status=status, changed_at=at))


async def _free_driver(session: AsyncSession, driver_id: int | None) -> None:
    if driver_id is None:
        return
    driver = (
        await session.execute(select(Driver).where(Driver.id == driver_id).with_for_update())
    ).scalar_one_or_none()
    if driver is not None and driver.status == DriverStatus.ON_TRIP:
        driver.status = DriverStatus.AVAILABLE


async def _active_vehicle(session: AsyncSession, driver_id: int) -> DriverVehicle:
    assignment = await session.scalar(
        select(DriverVehicle).where(
            DriverVehicle.driver_id == driver_id, DriverVehicle.assigned_to.is_(None)
        )
    )
    if assignment is None:
        raise UnprocessableError(
            f"driver {driver_id} has no vehicle assigned", code="driver_has_no_vehicle"
        )
    return assignment


async def get_ride(session: AsyncSession, ride_id: int) -> RideOut:
    return ride_to_out(await _load_ride(session, ride_id))


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------
async def request_ride(
    session: AsyncSession, *, rider_id: int, pickup_location_id: int, dropoff_location_id: int
) -> RideOut:
    if await session.get(Rider, rider_id) is None:
        raise NotFoundError(f"rider {rider_id} not found")

    pickup = await session.get(Location, pickup_location_id)
    dropoff = await session.get(Location, dropoff_location_id)
    if pickup is None:
        raise NotFoundError(f"pickup location {pickup_location_id} not found")
    if dropoff is None:
        raise NotFoundError(f"dropoff location {dropoff_location_id} not found")

    open_ride = await session.scalar(
        select(Ride.id).where(
            Ride.rider_id == rider_id,
            Ride.status.in_((RideStatus.REQUESTED, RideStatus.ACCEPTED, RideStatus.IN_PROGRESS)),
        )
    )
    if open_ride is not None:
        raise ConflictError("rider already has an open ride", code="rider_has_open_ride")

    now = utcnow()
    city = pickup.city
    surge = await get_surge_multiplier(session, city, now)

    distance = road_distance_miles(pickup.latitude, pickup.longitude, dropoff.latitude, dropoff.longitude)
    duration = estimate_duration_minutes(distance, city, now)
    quote = quote_default_fare(
        city_name=city, distance_miles=distance, duration_minutes=duration, surge_multiplier=surge
    )

    ride = Ride(
        rider_id=rider_id,
        pickup_location_id=pickup_location_id,
        dropoff_location_id=dropoff_location_id,
        requested_at=now,
        status=RideStatus.REQUESTED,
        distance_miles=Decimal(str(distance)),
    )
    session.add(ride)
    try:
        await session.flush()
    except IntegrityError as exc:  # backstop for the unique open-ride index
        await session.rollback()
        raise ConflictError("rider already has an open ride", code="rider_has_open_ride") from exc

    session.add(
        Fare(
            ride_id=ride.id,
            base_fare=quote.base_fare,
            distance_fare=quote.distance_fare,
            time_fare=quote.time_fare,
            surge_multiplier=quote.surge_multiplier,
            total_fare=quote.total_fare,
            computed_at=now,
        )
    )
    _add_history(session, ride, RideStatus.REQUESTED, now)

    await session.commit()
    return ride_to_out(await _load_ride(session, ride.id))


# ---------------------------------------------------------------------------
# State transitions
# ---------------------------------------------------------------------------
async def accept_ride(session: AsyncSession, ride_id: int, driver_id: int) -> RideOut:
    ride = await _lock_ride(session, ride_id)
    _assert_transition(ride, RideStatus.ACCEPTED)

    now = utcnow()
    if now - ride.requested_at > timedelta(seconds=settings.ride_accept_timeout_seconds):
        await session.rollback()
        raise ConflictError("ride request has expired", code="ride_expired")

    driver = (
        await session.execute(select(Driver).where(Driver.id == driver_id).with_for_update())
    ).scalar_one_or_none()
    if driver is None:
        raise NotFoundError(f"driver {driver_id} not found")
    if driver.status != DriverStatus.AVAILABLE:
        raise ConflictError(
            f"driver is '{driver.status.value}', not 'available'", code="driver_not_available"
        )

    already = await session.scalar(
        select(Ride.id).where(Ride.driver_id == driver_id, Ride.status.in_(ACTIVE_RIDE_STATUSES))
    )
    if already is not None:
        raise ConflictError("driver already has an active ride", code="driver_busy")

    assignment = await _active_vehicle(session, driver_id)

    ride.driver_id = driver_id
    ride.vehicle_id = assignment.vehicle_id  # frozen for the life of the ride
    ride.status = RideStatus.ACCEPTED
    ride.accepted_at = now
    driver.status = DriverStatus.ON_TRIP
    _add_history(session, ride, RideStatus.ACCEPTED, now)

    await session.commit()
    return ride_to_out(await _load_ride(session, ride.id))


async def start_ride(session: AsyncSession, ride_id: int) -> RideOut:
    ride = await _lock_ride(session, ride_id)
    _assert_transition(ride, RideStatus.IN_PROGRESS)

    now = utcnow()
    ride.status = RideStatus.IN_PROGRESS
    ride.start_time = now
    _add_history(session, ride, RideStatus.IN_PROGRESS, now)

    await session.commit()
    return ride_to_out(await _load_ride(session, ride.id))


async def complete_ride(
    session: AsyncSession, ride_id: int, distance_miles: float | None = None
) -> RideOut:
    ride = await _lock_ride(session, ride_id)
    _assert_transition(ride, RideStatus.COMPLETED)

    now = utcnow()
    if ride.start_time is None:
        raise ConflictError("ride has no start time", code="ride_not_started")
    if now < ride.start_time:
        raise ConflictError("clock skew: end time precedes start time", code="invalid_clock")

    pickup = await session.get(Location, ride.pickup_location_id)
    dropoff = await session.get(Location, ride.dropoff_location_id)
    assert pickup is not None and dropoff is not None  # guaranteed by FK

    distance = (
        Decimal(str(distance_miles))
        if distance_miles is not None
        else ride.distance_miles
        or Decimal(
            str(
                road_distance_miles(
                    pickup.latitude, pickup.longitude, dropoff.latitude, dropoff.longitude
                )
            )
        )
    )
    duration_minutes = max(0.5, (now - ride.start_time).total_seconds() / 60.0)

    vehicle = await session.get(Vehicle, ride.vehicle_id) if ride.vehicle_id else None
    if vehicle is None:
        raise ConflictError("ride has no vehicle", code="ride_has_no_vehicle")

    fare = (
        await session.execute(select(Fare).where(Fare.ride_id == ride.id).with_for_update())
    ).scalar_one_or_none()
    if fare is None:
        raise UnprocessableError("ride has no fare to finalize", code="fare_missing")

    # The surge locked in at request time applies; the metered distance and
    # duration replace the estimates.
    quote = quote_fare(
        make=vehicle.make,
        model=vehicle.model,
        city_name=pickup.city,
        distance_miles=float(distance),
        duration_minutes=duration_minutes,
        surge_multiplier=fare.surge_multiplier,
    )
    fare.base_fare = quote.base_fare
    fare.distance_fare = quote.distance_fare
    fare.time_fare = quote.time_fare
    fare.total_fare = quote.total_fare
    fare.computed_at = now

    ride.distance_miles = distance
    ride.status = RideStatus.COMPLETED
    ride.end_time = now
    await _free_driver(session, ride.driver_id)
    _add_history(session, ride, RideStatus.COMPLETED, now)

    await session.commit()
    return ride_to_out(await _load_ride(session, ride.id))


async def cancel_ride(
    session: AsyncSession, ride_id: int, *, cancelled_by: CancelledBy, reason: str
) -> RideOut:
    ride = await _lock_ride(session, ride_id)
    _assert_transition(ride, RideStatus.CANCELLED)

    now = utcnow()
    ride.status = RideStatus.CANCELLED
    ride.cancelled_by = cancelled_by
    ride.cancel_reason = reason
    await _free_driver(session, ride.driver_id)
    _add_history(session, ride, RideStatus.CANCELLED, now)

    await session.commit()
    return ride_to_out(await _load_ride(session, ride.id))


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------
async def list_rides(
    session: AsyncSession,
    *,
    status: RideStatus | None = None,
    rider_id: int | None = None,
    driver_id: int | None = None,
    city: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> RideListOut:
    filters = []
    if status is not None:
        filters.append(Ride.status == status)
    if rider_id is not None:
        filters.append(Ride.rider_id == rider_id)
    if driver_id is not None:
        filters.append(Ride.driver_id == driver_id)

    stmt = select(Ride)
    count_stmt = select(func.count(Ride.id))
    if city is not None:
        stmt = stmt.join(Location, Location.id == Ride.pickup_location_id)
        count_stmt = count_stmt.join(Location, Location.id == Ride.pickup_location_id)
        filters.append(Location.city == city)
    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)

    total = int(await session.scalar(count_stmt) or 0)
    rides = (
        await session.scalars(stmt.order_by(Ride.requested_at.desc(), Ride.id.desc()).limit(limit).offset(offset))
    ).all()

    return RideListOut(
        items=[ride_to_list_item(r) for r in rides], total=total, limit=limit, offset=offset
    )

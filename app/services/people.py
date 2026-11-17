"""Riders, drivers, vehicles and the read models built on top of them."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.enums import DriverStatus, RideStatus
from app.errors import ConflictError, NotFoundError, UnprocessableError
from app.enums import PaymentStatus
from app.models import (
    DRIVER_RATING_VIEW,
    Driver,
    DriverLocationLatest,
    DriverVehicle,
    Location,
    Payment,
    Ride,
    Rider,
    Vehicle,
)
from app.cities import CITY_NAMES
from app.schemas import (
    DriverEarningsOut,
    DriverLocationOut,
    DriverOut,
    DriverVehicleOut,
    RiderHistoryOut,
    RiderOut,
)
from app.services.serializers import driver_to_out, ride_to_list_item, vehicle_to_out


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Riders
# ---------------------------------------------------------------------------
async def create_rider(session: AsyncSession, name: str, email: str, phone: str) -> RiderOut:
    rider = Rider(name=name, email=email.strip().lower(), phone=phone.strip(), created_at=utcnow())
    session.add(rider)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError(
            "a rider with this email or phone already exists", code="rider_exists"
        ) from exc
    await session.commit()
    return RiderOut.model_validate(rider)


async def get_rider(session: AsyncSession, rider_id: int) -> RiderOut:
    rider = await session.get(Rider, rider_id)
    if rider is None:
        raise NotFoundError(f"rider {rider_id} not found")
    return RiderOut.model_validate(rider)


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------
async def _driver_rating(session: AsyncSession, driver_id: int) -> tuple[float | None, int]:
    row = (
        await session.execute(
            text(f"SELECT avg_rating, rating_count FROM {DRIVER_RATING_VIEW} WHERE driver_id = :d"),
            {"d": driver_id},
        )
    ).first()
    if row is None:
        return None, 0
    count = int(row.rating_count or 0)
    avg = float(row.avg_rating) if count else None
    return avg, count


async def _current_assignment(
    session: AsyncSession, driver_id: int
) -> tuple[DriverVehicle, Vehicle] | None:
    row = (
        await session.execute(
            select(DriverVehicle, Vehicle)
            .join(Vehicle, Vehicle.id == DriverVehicle.vehicle_id)
            .where(DriverVehicle.driver_id == driver_id, DriverVehicle.assigned_to.is_(None))
        )
    ).first()
    if row is None:
        return None
    return row[0], row[1]


async def get_driver(session: AsyncSession, driver_id: int) -> DriverOut:
    driver = await session.get(Driver, driver_id)
    if driver is None:
        raise NotFoundError(f"driver {driver_id} not found")
    avg, count = await _driver_rating(session, driver_id)
    assignment = await _current_assignment(session, driver_id)
    loc = await session.get(DriverLocationLatest, driver_id)
    return driver_to_out(
        driver,
        avg_rating=avg,
        rating_count=count,
        current_vehicle=assignment[1] if assignment else None,
        city=loc.city if loc else None,
    )


async def list_drivers(
    session: AsyncSession,
    *,
    status: DriverStatus | None = None,
    city: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[DriverOut]:
    stmt = select(Driver).order_by(Driver.id)
    if status is not None:
        stmt = stmt.where(Driver.status == status)
    if city is not None:
        stmt = stmt.join(
            DriverLocationLatest, DriverLocationLatest.driver_id == Driver.id
        ).where(DriverLocationLatest.city == city)
    drivers = (await session.scalars(stmt.limit(limit).offset(offset))).all()

    # Batch the two side queries instead of one round trip per driver.
    ids = [d.id for d in drivers]
    ratings: dict[int, tuple[float | None, int]] = {}
    vehicles: dict[int, Vehicle] = {}
    cities: dict[int, str] = {}
    if ids:
        rows = (
            await session.execute(
                text(
                    f"SELECT driver_id, avg_rating, rating_count FROM {DRIVER_RATING_VIEW} "
                    "WHERE driver_id = ANY(:ids)"
                ),
                {"ids": ids},
            )
        ).all()
        for row in rows:
            count = int(row.rating_count or 0)
            ratings[row.driver_id] = (float(row.avg_rating) if count else None, count)

        vrows = (
            await session.execute(
                select(DriverVehicle.driver_id, Vehicle)
                .join(Vehicle, Vehicle.id == DriverVehicle.vehicle_id)
                .where(DriverVehicle.driver_id.in_(ids), DriverVehicle.assigned_to.is_(None))
            )
        ).all()
        vehicles = {r[0]: r[1] for r in vrows}

        lrows = (
            await session.execute(
                select(DriverLocationLatest.driver_id, DriverLocationLatest.city).where(
                    DriverLocationLatest.driver_id.in_(ids)
                )
            )
        ).all()
        cities = {r[0]: r[1] for r in lrows}

    return [
        driver_to_out(
            d,
            avg_rating=ratings.get(d.id, (None, 0))[0],
            rating_count=ratings.get(d.id, (None, 0))[1],
            current_vehicle=vehicles.get(d.id),
            city=cities.get(d.id),
        )
        for d in drivers
    ]


async def create_driver(session: AsyncSession, name: str, license_number: str) -> DriverOut:
    driver = Driver(
        name=name,
        license_number=license_number.strip().upper(),
        status=DriverStatus.OFFLINE,
        created_at=utcnow(),
    )
    session.add(driver)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError(
            "a driver with this license number already exists", code="driver_exists"
        ) from exc
    await session.commit()
    return await get_driver(session, driver.id)


async def set_driver_status(session: AsyncSession, driver_id: int, online: bool) -> DriverOut:
    driver = (
        await session.execute(
            select(Driver).where(Driver.id == driver_id).with_for_update()
        )
    ).scalar_one_or_none()
    if driver is None:
        raise NotFoundError(f"driver {driver_id} not found")

    if driver.status == DriverStatus.SUSPENDED:
        raise ConflictError("suspended drivers cannot change status", code="driver_suspended")
    if driver.status == DriverStatus.ON_TRIP:
        raise ConflictError(
            "driver is on a trip; finish or cancel the ride first", code="driver_on_trip"
        )

    driver.status = DriverStatus.AVAILABLE if online else DriverStatus.OFFLINE

    # A driver must have a known city before they can take requests; surge and
    # dispatch are city-scoped.
    if online:
        latest = await session.get(DriverLocationLatest, driver_id)
        if latest is None:
            raise ConflictError(
                "driver has no known location; send a location ping before going online",
                code="driver_location_unknown",
            )
        latest.updated_at = utcnow()

    await session.commit()
    return await get_driver(session, driver_id)


async def assign_vehicle(
    session: AsyncSession,
    driver_id: int,
    *,
    vehicle_id: int | None = None,
    new_vehicle: dict | None = None,
) -> DriverVehicleOut:
    """Assign a vehicle, closing any previous active assignment.

    The whole swap happens in one transaction while holding the driver row, so
    two concurrent assignments cannot leave the driver with two active vehicles.
    """
    driver = (
        await session.execute(
            select(Driver).where(Driver.id == driver_id).with_for_update()
        )
    ).scalar_one_or_none()
    if driver is None:
        raise NotFoundError(f"driver {driver_id} not found")

    now = utcnow()
    if new_vehicle:
        vehicle = Vehicle(**new_vehicle)
        session.add(vehicle)
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            raise ConflictError(
                "a vehicle with this license plate already exists", code="vehicle_exists"
            ) from exc
    else:
        vehicle = await session.get(Vehicle, vehicle_id)
        if vehicle is None:
            raise NotFoundError(f"vehicle {vehicle_id} not found")

    current = await session.scalar(
        select(DriverVehicle).where(
            DriverVehicle.driver_id == driver_id, DriverVehicle.assigned_to.is_(None)
        )
    )
    if current is not None:
        if current.vehicle_id == vehicle.id:
            return DriverVehicleOut(
                vehicle_id=current.vehicle_id,
                assigned_from=current.assigned_from,
                assigned_to=current.assigned_to,
                vehicle=vehicle_to_out(vehicle),
            )
        current.assigned_to = now

    assignment = DriverVehicle(
        driver_id=driver_id, vehicle_id=vehicle.id, assigned_from=now, assigned_to=None
    )
    session.add(assignment)
    await session.commit()

    return DriverVehicleOut(
        vehicle_id=vehicle.id,
        assigned_from=now,
        assigned_to=None,
        vehicle=vehicle_to_out(vehicle),
    )


async def ping_location(
    session: AsyncSession,
    driver_id: int,
    *,
    latitude: float,
    longitude: float,
    city: str,
    location_id: int | None = None,
) -> DriverLocationOut:
    if await session.get(Driver, driver_id) is None:
        raise NotFoundError(f"driver {driver_id} not found")
    if city not in CITY_NAMES:
        raise UnprocessableError(
            f"unknown city '{city}'", code="unknown_city", details={"supported": list(CITY_NAMES)}
        )
    if location_id is not None and await session.get(Location, location_id) is None:
        raise NotFoundError(f"location {location_id} not found")

    now = utcnow()
    latest = await session.get(DriverLocationLatest, driver_id)
    if latest is None:
        latest = DriverLocationLatest(
            driver_id=driver_id,
            location_id=location_id,
            city=city,
            latitude=latitude,
            longitude=longitude,
            updated_at=now,
        )
        session.add(latest)
    else:
        latest.location_id = location_id
        latest.city = city
        latest.latitude = latitude
        latest.longitude = longitude
        latest.updated_at = now
    await session.commit()

    return DriverLocationOut(
        driver_id=driver_id,
        city=city,
        latitude=float(latitude),
        longitude=float(longitude),
        updated_at=now,
    )


async def vehicle_history(session: AsyncSession, driver_id: int) -> list[DriverVehicleOut]:
    if await session.get(Driver, driver_id) is None:
        raise NotFoundError(f"driver {driver_id} not found")
    rows = (
        await session.execute(
            select(DriverVehicle, Vehicle)
            .join(Vehicle, Vehicle.id == DriverVehicle.vehicle_id)
            .where(DriverVehicle.driver_id == driver_id)
            .order_by(DriverVehicle.assigned_from.desc())
        )
    ).all()
    return [
        DriverVehicleOut(
            vehicle_id=assignment.vehicle_id,
            assigned_from=assignment.assigned_from,
            assigned_to=assignment.assigned_to,
            vehicle=vehicle_to_out(vehicle),
        )
        for assignment, vehicle in rows
    ]


async def driver_earnings(
    session: AsyncSession, driver_id: int, *, start: datetime | None, end: datetime | None
) -> DriverEarningsOut:
    if await session.get(Driver, driver_id) is None:
        raise NotFoundError(f"driver {driver_id} not found")

    filters = [
        Ride.driver_id == driver_id,
        Ride.status == RideStatus.COMPLETED,
        Payment.payment_status == PaymentStatus.CAPTURED,
    ]
    if start is not None:
        filters.append(Payment.transaction_time >= start)
    if end is not None:
        filters.append(Payment.transaction_time <= end)

    row = (
        await session.execute(
            select(
                func.count(func.distinct(Ride.id)),
                func.coalesce(func.sum(Payment.amount) - func.sum(Payment.tip_amount), 0),
                func.coalesce(func.sum(Payment.tip_amount), 0),
            )
            .select_from(Ride)
            .join(Payment, Payment.ride_id == Ride.id)
            .where(*filters)
        )
    ).one()

    rides_completed = int(row[0] or 0)
    gross = float(row[1] or 0)
    tips = float(row[2] or 0)
    fee = round(gross * settings.platform_fee_rate, 2)
    avg, count = await _driver_rating(session, driver_id)

    return DriverEarningsOut(
        driver_id=driver_id,
        period_start=start,
        period_end=end,
        rides_completed=rides_completed,
        gross_fare=round(gross, 2),
        tips=round(tips, 2),
        platform_fee=fee,
        net_earnings=round(gross - fee + tips, 2),
        avg_rating=round(avg, 2) if avg is not None else None,
        rating_count=count,
    )


async def rider_history(
    session: AsyncSession, rider_id: int, *, limit: int = 20, offset: int = 0
) -> RiderHistoryOut:
    if await session.get(Rider, rider_id) is None:
        raise NotFoundError(f"rider {rider_id} not found")

    totals = (
        await session.execute(
            select(
                func.count(Ride.id),
                func.count(Ride.id).filter(Ride.status == RideStatus.COMPLETED),
                func.count(Ride.id).filter(Ride.status == RideStatus.CANCELLED),
            ).where(Ride.rider_id == rider_id)
        )
    ).one()

    spend = await session.scalar(
        select(func.coalesce(func.sum(Payment.amount + Payment.tip_amount), 0))
        .select_from(Ride)
        .join(Payment, Payment.ride_id == Ride.id)
        .where(
            Ride.rider_id == rider_id,
            Ride.status == RideStatus.COMPLETED,
            Payment.payment_status == PaymentStatus.CAPTURED,
        )
    )

    avg_rating = await session.scalar(
        text("SELECT AVG(rating_for_driver) FROM ride_ratings WHERE rider_id = :r"),
        {"r": rider_id},
    )

    rides = (
        await session.scalars(
            select(Ride)
            .where(Ride.rider_id == rider_id)
            .order_by(Ride.requested_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    return RiderHistoryOut(
        rider_id=rider_id,
        rides_total=int(totals[0] or 0),
        rides_completed=int(totals[1] or 0),
        rides_cancelled=int(totals[2] or 0),
        total_spend=round(float(spend or 0), 2),
        avg_rating_given=round(float(avg_rating), 2) if avg_rating is not None else None,
        limit=limit,
        offset=offset,
        items=[ride_to_list_item(r) for r in rides],
    )

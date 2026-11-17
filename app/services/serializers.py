"""ORM -> API model translation.

Relationships used here are eager (``lazy="selectin"``) so no implicit IO can
happen inside a serializer under asyncio.
"""

from __future__ import annotations

from app.enums import VehicleTier
from app.models import Driver, Payment, Ride, Vehicle
from app.pricing import vehicle_tier
from app.schemas import (
    DriverOut,
    FareOut,
    LocationOut,
    PaymentOut,
    RideListItem,
    RideOut,
    RideRatingOut,
    RideStatusHistoryOut,
    VehicleOut,
)


def vehicle_to_out(vehicle: Vehicle) -> VehicleOut:
    return VehicleOut(
        id=vehicle.id,
        make=vehicle.make,
        model=vehicle.model,
        year=vehicle.year,
        color=vehicle.color,
        license_plate=vehicle.license_plate,
        tier=vehicle_tier(vehicle.make, vehicle.model) or VehicleTier.ECONOMY,
    )


def payment_to_out(payment: Payment) -> PaymentOut:
    return PaymentOut.model_validate(payment)


def ride_to_out(ride: Ride, payment: Payment | None = None) -> RideOut:
    attempts = list(ride.payments or [])
    latest = payment or (attempts[-1] if attempts else None)
    return RideOut(
        id=ride.id,
        status=ride.status,
        rider_id=ride.rider_id,
        driver_id=ride.driver_id,
        vehicle_id=ride.vehicle_id,
        pickup=LocationOut.model_validate(ride.pickup_location),
        dropoff=LocationOut.model_validate(ride.dropoff_location),
        requested_at=ride.requested_at,
        accepted_at=ride.accepted_at,
        start_time=ride.start_time,
        end_time=ride.end_time,
        distance_miles=float(ride.distance_miles) if ride.distance_miles is not None else None,
        cancel_reason=ride.cancel_reason,
        cancelled_by=ride.cancelled_by,
        fare=FareOut.model_validate(ride.fare) if ride.fare else None,
        payment=payment_to_out(latest) if latest else None,
        payment_attempts=len(attempts),
        rating=RideRatingOut.model_validate(ride.rating) if ride.rating else None,
        status_history=[RideStatusHistoryOut.model_validate(h) for h in ride.status_history],
    )


def ride_to_list_item(ride: Ride) -> RideListItem:
    return RideListItem(
        id=ride.id,
        status=ride.status,
        rider_id=ride.rider_id,
        driver_id=ride.driver_id,
        city=ride.pickup_location.city,
        requested_at=ride.requested_at,
        completed_at=ride.end_time,
        distance_miles=float(ride.distance_miles) if ride.distance_miles is not None else None,
        total_fare=float(ride.fare.total_fare) if ride.fare else None,
    )


def driver_to_out(
    driver: Driver,
    *,
    avg_rating: float | None,
    rating_count: int,
    current_vehicle: Vehicle | None,
    city: str | None,
) -> DriverOut:
    return DriverOut(
        id=driver.id,
        name=driver.name,
        license_number=driver.license_number,
        status=driver.status,
        created_at=driver.created_at,
        avg_rating=round(avg_rating, 2) if avg_rating is not None else None,
        rating_count=rating_count,
        current_vehicle=vehicle_to_out(current_vehicle) if current_vehicle else None,
        city=city,
    )

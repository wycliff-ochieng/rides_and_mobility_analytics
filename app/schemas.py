"""Pydantic v2 request/response models.

Money is stored as NUMERIC in the database and surfaced as JSON numbers here.
Inputs are strict (``extra="forbid"``) so a typo in a client payload fails loudly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.enums import CancelledBy, DriverStatus, PaymentMethod, PaymentStatus, RideStatus, VehicleTier

Money = Annotated[float, Field(ge=0, le=1_000_000)]
Rating = Annotated[int, Field(ge=1, le=5)]


class APIModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


# ---------------------------------------------------------------------------
# People & fleet
# ---------------------------------------------------------------------------
class RiderCreate(APIModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str = Field(min_length=7, max_length=32, pattern=r"^\+?[0-9\-() .]{7,32}$")


class RiderOut(APIModel):
    id: int
    name: str
    email: str
    phone: str
    created_at: datetime


class DriverCreate(APIModel):
    name: str = Field(min_length=1, max_length=120)
    license_number: str = Field(min_length=4, max_length=40)


class VehicleCreate(APIModel):
    make: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=60)
    year: int = Field(ge=1980, le=2100)
    color: str = Field(min_length=1, max_length=30)
    license_plate: str = Field(min_length=2, max_length=16)


class VehicleOut(APIModel):
    id: int
    make: str
    model: str
    year: int
    color: str
    license_plate: str
    tier: VehicleTier | None = None


class DriverVehicleAssign(APIModel):
    """Either point at an existing vehicle or create one in the same call."""

    vehicle_id: int | None = Field(default=None, gt=0)
    new_vehicle: VehicleCreate | None = None

    @model_validator(mode="after")
    def exactly_one(self) -> DriverVehicleAssign:
        if (self.vehicle_id is None) == (self.new_vehicle is None):
            raise ValueError("provide exactly one of vehicle_id or new_vehicle")
        return self


class DriverStatusUpdate(APIModel):
    status: Literal["online", "offline"]


class DriverVehicleOut(APIModel):
    vehicle_id: int
    assigned_from: datetime
    assigned_to: datetime | None
    vehicle: VehicleOut


class DriverOut(APIModel):
    id: int
    name: str
    license_number: str
    status: DriverStatus
    created_at: datetime
    avg_rating: float | None = None
    rating_count: int = 0
    current_vehicle: VehicleOut | None = None
    city: str | None = None


class DriverStatusOut(APIModel):
    id: int
    status: DriverStatus


class DriverLocationPing(APIModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    city: str = Field(min_length=1, max_length=80)
    location_id: int | None = Field(default=None, gt=0)


class DriverLocationOut(APIModel):
    driver_id: int
    city: str
    latitude: float
    longitude: float
    updated_at: datetime


class LocationOut(APIModel):
    id: int
    address_line: str
    city: str
    state: str
    zip_code: str
    latitude: float
    longitude: float


# ---------------------------------------------------------------------------
# Rides
# ---------------------------------------------------------------------------
class FareOut(APIModel):
    base_fare: float
    distance_fare: float
    time_fare: float
    surge_multiplier: float
    total_fare: float


class PaymentOut(APIModel):
    id: int
    ride_id: int
    amount: float
    tip_amount: float
    payment_method: PaymentMethod
    payment_status: PaymentStatus
    transaction_time: datetime
    idempotency_key: str | None = None
    failure_reason: str | None = None


class RideRatingOut(APIModel):
    id: int
    ride_id: int
    rider_id: int
    driver_id: int
    rating_for_driver: int
    created_at: datetime


class RideStatusHistoryOut(APIModel):
    status: RideStatus
    changed_at: datetime


class LocationCreate(APIModel):
    address_line: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=80)
    state: str = Field(min_length=2, max_length=2)
    zip_code: str = Field(min_length=3, max_length=10)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class RideCreate(APIModel):
    rider_id: int = Field(gt=0)
    pickup_location_id: int = Field(gt=0)
    dropoff_location_id: int = Field(gt=0)

    @model_validator(mode="after")
    def distinct_locations(self) -> RideCreate:
        if self.pickup_location_id == self.dropoff_location_id:
            raise ValueError("pickup and dropoff must differ")
        return self


class RideOut(APIModel):
    id: int
    status: RideStatus
    rider_id: int
    driver_id: int | None
    vehicle_id: int | None
    pickup: LocationOut
    dropoff: LocationOut
    requested_at: datetime
    accepted_at: datetime | None
    start_time: datetime | None
    end_time: datetime | None
    distance_miles: float | None
    cancel_reason: str | None
    cancelled_by: CancelledBy | None
    fare: FareOut | None
    payment: PaymentOut | None = None
    payment_attempts: int = 0
    rating: RideRatingOut | None
    status_history: list[RideStatusHistoryOut] = Field(default_factory=list)


class RideListItem(APIModel):
    id: int
    status: RideStatus
    rider_id: int
    driver_id: int | None
    city: str
    requested_at: datetime
    completed_at: datetime | None
    distance_miles: float | None
    total_fare: float | None


class RideListOut(APIModel):
    items: list[RideListItem]
    total: int
    limit: int
    offset: int


class RideAccept(APIModel):
    driver_id: int = Field(gt=0)


class RideStart(APIModel):
    pass


class RideComplete(APIModel):
    distance_miles: float | None = Field(default=None, ge=0, le=2000)


class RideCancel(APIModel):
    cancelled_by: CancelledBy
    cancel_reason: str = Field(min_length=1, max_length=200)


class PaymentCreate(APIModel):
    payment_method: PaymentMethod
    tip_amount: Money = 0.0


class RatingCreate(APIModel):
    rider_id: int = Field(gt=0)
    rating_for_driver: Rating


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
class DriverEarningsOut(APIModel):
    driver_id: int
    period_start: datetime | None
    period_end: datetime | None
    rides_completed: int
    gross_fare: float
    tips: float
    platform_fee: float
    net_earnings: float
    avg_rating: float | None
    rating_count: int


class RiderHistoryOut(APIModel):
    rider_id: int
    rides_total: int
    rides_completed: int
    rides_cancelled: int
    total_spend: float
    avg_rating_given: float | None
    limit: int
    offset: int
    items: list[RideListItem]


# ---------------------------------------------------------------------------
# Meta
# ---------------------------------------------------------------------------
class HealthOut(APIModel):
    status: str
    database: str
    version: str
    uptime_seconds: float


class ErrorDetail(APIModel):
    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)
    request_id: str | None = None


class ErrorResponse(APIModel):
    error: ErrorDetail

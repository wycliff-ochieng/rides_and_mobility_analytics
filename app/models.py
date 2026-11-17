"""SQLAlchemy models for the RideWave OLTP schema (3NF).

Design notes that matter for the rest of the codebase:

* Money is ``NUMERIC(10, 2)``; never float.
* Timestamps are ``TIMESTAMPTZ``. The DB clock is authoritative where it counts
  (``server_default=now()``), but the simulator writes explicit history.
* A ride's ``vehicle_id`` is frozen when the ride is accepted. ``driver_vehicles``
  keeps the assignment history, so later vehicle swaps cannot rewrite history.
* ``drivers`` has **no** rating column: ratings live only in ``ride_ratings`` and
  are aggregated by the ``driver_rating_stats`` view. See docs/normalization.md.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.enums import (
    CancelledBy,
    DriverStatus,
    PaymentMethod,
    PaymentStatus,
    RideStatus,
)

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_N_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _enum(python_enum, name: str) -> SAEnum:
    """Native PostgreSQL enum using the lowercase member *values*."""
    return SAEnum(
        python_enum,
        name=name,
        native_enum=True,
        create_constraint=False,
        validate_strings=True,
        values_callable=lambda e: [member.value for member in e],
    )


driver_status_enum = _enum(DriverStatus, "driver_status")
ride_status_enum = _enum(RideStatus, "ride_status")
payment_method_enum = _enum(PaymentMethod, "payment_method")
payment_status_enum = _enum(PaymentStatus, "payment_status")
cancelled_by_enum = _enum(CancelledBy, "cancelled_by")


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------
class Rider(Base):
    __tablename__ = "riders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    phone: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    rides: Mapped[list[Ride]] = relationship(back_populates="rider", lazy="raise")


class Driver(Base):
    __tablename__ = "drivers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    license_number: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    status: Mapped[DriverStatus] = mapped_column(
        driver_status_enum, nullable=False, server_default=text("'offline'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_drivers_status", "status"),)


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    make: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(60), nullable=False)
    year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    color: Mapped[str] = mapped_column(String(30), nullable=False)
    license_plate: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("year BETWEEN 1980 AND 2100", name="year_range"),
    )


class DriverVehicle(Base):
    """Assignment history: which driver used which vehicle, and when.

    At most one *active* assignment (``assigned_to IS NULL``) per driver,
    enforced by a partial unique index.
    """

    __tablename__ = "driver_vehicles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    driver_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("drivers.id", ondelete="RESTRICT"), nullable=False
    )
    vehicle_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("vehicles.id", ondelete="RESTRICT"), nullable=False
    )
    assigned_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    assigned_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "assigned_to IS NULL OR assigned_to > assigned_from",
            name="assignment_window",
        ),
        Index("ix_driver_vehicles_driver_id", "driver_id"),
        Index("ix_driver_vehicles_vehicle_id", "vehicle_id"),
        Index(
            "uq_driver_vehicles_one_active",
            "driver_id",
            unique=True,
            postgresql_where=text("assigned_to IS NULL"),
        ),
    )


class Location(Base):
    __tablename__ = "locations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    address_line: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    state: Mapped[str] = mapped_column(String(2), nullable=False)
    zip_code: Mapped[str] = mapped_column(String(10), nullable=False)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "address_line", "city", "state", "zip_code", name="uq_locations_address"
        ),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="latitude_range"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="longitude_range"),
        Index("ix_locations_city", "city"),
    )


# ---------------------------------------------------------------------------
# Rides
# ---------------------------------------------------------------------------
class Ride(Base):
    __tablename__ = "rides"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    rider_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("riders.id", ondelete="RESTRICT"), nullable=False
    )
    driver_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("drivers.id", ondelete="RESTRICT")
    )
    vehicle_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("vehicles.id", ondelete="RESTRICT")
    )
    pickup_location_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    dropoff_location_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[RideStatus] = mapped_column(
        ride_status_enum, nullable=False, server_default=text("'requested'")
    )
    distance_miles: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    cancel_reason: Mapped[str | None] = mapped_column(String(200))
    cancelled_by: Mapped[CancelledBy | None] = mapped_column(cancelled_by_enum)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "end_time IS NULL OR start_time IS NULL OR end_time >= start_time",
            name="time_order",
        ),
        CheckConstraint(
            "status <> 'completed' OR (start_time IS NOT NULL AND end_time IS NOT NULL)",
            name="completed_has_times",
        ),
        CheckConstraint(
            "status <> 'cancelled' OR cancelled_by IS NOT NULL",
            name="cancelled_has_actor",
        ),
        CheckConstraint(
            "distance_miles IS NULL OR distance_miles >= 0", name="distance_non_negative"
        ),
        CheckConstraint(
            "vehicle_id IS NULL OR driver_id IS NOT NULL",
            name="vehicle_requires_driver",
        ),
        # Once a ride is accepted it must identify who is driving it, and once
        # completed it must identify the vehicle that was used.
        CheckConstraint(
            "status NOT IN ('accepted', 'in_progress', 'completed') OR driver_id IS NOT NULL",
            name="progress_has_driver",
        ),
        CheckConstraint(
            "status <> 'completed' OR vehicle_id IS NOT NULL",
            name="completed_has_vehicle",
        ),
        # A driver may hold at most one in-flight ride.
        Index(
            "uq_rides_one_active_per_driver",
            "driver_id",
            unique=True,
            postgresql_where=text("status IN ('accepted', 'in_progress')"),
        ),
        # ... and a rider may have only one open ride at a time.
        Index(
            "uq_rides_one_open_per_rider",
            "rider_id",
            unique=True,
            postgresql_where=text("status IN ('requested', 'accepted', 'in_progress')"),
        ),
        Index("ix_rides_status", "status"),
        Index("ix_rides_requested_at", "requested_at"),
        Index("ix_rides_driver_id", "driver_id"),
        Index("ix_rides_rider_id", "rider_id"),
    )

    rider: Mapped[Rider] = relationship(back_populates="rides", lazy="raise")
    driver: Mapped[Driver | None] = relationship(lazy="raise")
    vehicle: Mapped[Vehicle | None] = relationship(lazy="raise")
    pickup_location: Mapped[Location] = relationship(
        foreign_keys=[pickup_location_id], lazy="selectin"
    )
    dropoff_location: Mapped[Location] = relationship(
        foreign_keys=[dropoff_location_id], lazy="selectin"
    )
    fare: Mapped[Fare | None] = relationship(
        back_populates="ride", uselist=False, lazy="selectin"
    )
    payments: Mapped[list[Payment]] = relationship(
        back_populates="ride", lazy="selectin", order_by="Payment.transaction_time"
    )
    rating: Mapped[RideRating | None] = relationship(
        back_populates="ride", uselist=False, lazy="selectin"
    )
    status_history: Mapped[list[RideStatusHistory]] = relationship(
        back_populates="ride", lazy="selectin", order_by="RideStatusHistory.changed_at"
    )


class RideStatusHistory(Base):
    __tablename__ = "ride_status_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ride_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rides.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[RideStatus] = mapped_column(ride_status_enum, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_ride_status_history_ride_id", "ride_id", "changed_at"),)

    ride: Mapped[Ride] = relationship(back_populates="status_history", lazy="raise")


class Fare(Base):
    """Fare breakdown for a ride.

    A separate table (rather than columns on ``rides``) because the fare is a
    distinct entity with its own lifecycle: an estimate at request time, then
    finalized at completion. See docs/normalization.md.
    """

    __tablename__ = "fares"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ride_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    base_fare: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    distance_fare: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    time_fare: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    surge_multiplier: Mapped[Decimal] = mapped_column(Numeric(4, 2), nullable=False)
    total_fare: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "base_fare >= 0 AND distance_fare >= 0 AND time_fare >= 0 AND total_fare >= 0",
            name="amounts_non_negative",
        ),
        CheckConstraint("surge_multiplier >= 1 AND surge_multiplier <= 10", name="surge_range"),
    )

    ride: Mapped[Ride] = relationship(back_populates="fare", lazy="raise")


class Payment(Base):
    """A single payment *attempt*.

    A ride may have several attempts (retries); ``idempotency_key`` is globally
    unique so a replayed request can never create a second charge.
    """

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ride_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rides.id", ondelete="RESTRICT"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    tip_amount: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, server_default=text("0")
    )
    payment_method: Mapped[PaymentMethod] = mapped_column(payment_method_enum, nullable=False)
    payment_status: Mapped[PaymentStatus] = mapped_column(
        payment_status_enum, nullable=False, server_default=text("'pending'")
    )
    transaction_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        CheckConstraint("tip_amount >= 0", name="tip_non_negative"),
        Index("ix_payments_ride_id", "ride_id"),
        Index("ix_payments_status", "payment_status"),
    )

    ride: Mapped[Ride] = relationship(back_populates="payments", lazy="raise")


class RideRating(Base):
    __tablename__ = "ride_ratings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ride_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rides.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    rider_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("riders.id", ondelete="RESTRICT"), nullable=False
    )
    driver_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("drivers.id", ondelete="RESTRICT"), nullable=False
    )
    rating_for_driver: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("rating_for_driver BETWEEN 1 AND 5", name="rating_range"),
        Index("ix_ride_ratings_driver_id", "driver_id"),
        Index("ix_ride_ratings_rider_id", "rider_id"),
    )

    ride: Mapped[Ride] = relationship(back_populates="rating", lazy="raise")


class DriverLocationLatest(Base):
    """Cache of each driver's last known position.

    This is the one intentional denormalization in the OLTP schema: it is a
    serving-side projection written on every location ping, not a source of
    truth. ``city`` is repeated here so dispatch/surge queries never need a
    geospatial join. Justified in docs/normalization.md.
    """

    __tablename__ = "driver_locations_latest"

    driver_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("drivers.id", ondelete="CASCADE"), primary_key=True
    )
    location_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("locations.id", ondelete="SET NULL")
    )
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_driver_locations_latest_city", "city"),)


#: View (created by the initial migration) aggregating ratings per driver.
DRIVER_RATING_VIEW = "driver_rating_stats"
DRIVER_RATING_VIEW_SQL = f"""
CREATE VIEW {DRIVER_RATING_VIEW} AS
SELECT
    d.id                                   AS driver_id,
    COALESCE(AVG(r.rating_for_driver), 0)::numeric(3, 2) AS avg_rating,
    COUNT(r.id)                            AS rating_count
FROM drivers d
LEFT JOIN ride_ratings r ON r.driver_id = d.id
GROUP BY d.id
"""

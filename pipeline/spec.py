"""Table contracts shared by extraction and the Redshift loader.

The column order is the CSV column order and must match ``pipeline/staging.sql``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    watermark: str
    append_only: bool = False


TABLES: tuple[TableSpec, ...] = (
    TableSpec(
        "locations",
        (
            "id",
            "address_line",
            "city",
            "state",
            "zip_code",
            "latitude",
            "longitude",
            "created_at",
            "updated_at",
        ),
        "updated_at",
    ),
    TableSpec(
        "riders",
        ("id", "name", "email", "phone", "created_at", "updated_at"),
        "updated_at",
    ),
    TableSpec(
        "drivers",
        ("id", "name", "license_number", "status", "created_at", "updated_at"),
        "updated_at",
    ),
    TableSpec(
        "vehicles",
        ("id", "make", "model", "year", "color", "license_plate", "created_at", "updated_at"),
        "updated_at",
    ),
    TableSpec(
        "driver_vehicles",
        ("id", "driver_id", "vehicle_id", "assigned_from", "assigned_to", "updated_at"),
        "updated_at",
    ),
    TableSpec(
        "driver_locations_latest",
        ("driver_id", "location_id", "city", "latitude", "longitude", "updated_at"),
        "updated_at",
    ),
    TableSpec(
        "rides",
        (
            "id",
            "rider_id",
            "driver_id",
            "vehicle_id",
            "pickup_location_id",
            "dropoff_location_id",
            "requested_at",
            "accepted_at",
            "start_time",
            "end_time",
            "status",
            "distance_miles",
            "cancel_reason",
            "cancelled_by",
            "updated_at",
        ),
        "updated_at",
    ),
    TableSpec(
        "ride_status_history",
        ("id", "ride_id", "status", "changed_at"),
        "id",
        append_only=True,
    ),
    TableSpec(
        "fares",
        (
            "id",
            "ride_id",
            "base_fare",
            "distance_fare",
            "time_fare",
            "surge_multiplier",
            "total_fare",
            "computed_at",
            "updated_at",
        ),
        "updated_at",
    ),
    TableSpec(
        "payments",
        (
            "id",
            "ride_id",
            "amount",
            "tip_amount",
            "payment_method",
            "payment_status",
            "transaction_time",
            "idempotency_key",
            "failure_reason",
            "updated_at",
        ),
        "updated_at",
    ),
    TableSpec(
        "ride_ratings",
        ("id", "ride_id", "rider_id", "driver_id", "rating_for_driver", "created_at"),
        "id",
        append_only=True,
    ),
)

BY_NAME = {spec.name: spec for spec in TABLES}


def predicate(spec: TableSpec, after, until: datetime | None) -> str:
    """SQL predicate for one batch.

    First run: no lower bound, so the whole table lands in bronze. Later runs:
    strictly greater than the stored watermark. Mutable tables also get an
    upper bound so rows written during the run belong to the next batch.
    """
    clauses: list[str] = []
    if after is not None:
        if spec.append_only:
            clauses.append(f'"{spec.watermark}" > {int(after)}')
        else:
            clauses.append(f"\"{spec.watermark}\" > '{after.isoformat()}'")
    if not spec.append_only and until is not None:
        clauses.append(f"\"{spec.watermark}\" <= '{until.isoformat()}'")
    return " AND ".join(clauses) or "TRUE"

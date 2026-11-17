"""add audit timestamps and change-signal triggers

Adds ``updated_at`` to every mutable table and ``created_at`` to the two tables
that had no timestamp at all. A pair of row triggers keeps the columns honest
for *every* writer:

* ``audit_row_timestamps``  — tables with both ``created_at`` and ``updated_at``.
* ``audit_updated_at``      — tables where the business event time already plays
  the role of ``created_at`` (``rides.requested_at``, ``payments.transaction_time``,
  ``fares.computed_at``, ``driver_vehicles.assigned_from``).

The trigger prefers an explicit value supplied by the writer (historical
backfills), then the transaction-local ``app.clock`` setting, then ``now()``.
``app.clock`` lets the simulator stamp historical writes without rewriting row
data; it is set with ``SET LOCAL`` / ``set_config(..., true)`` and dies with the
transaction.

Revision ID: a1c4f0b7d920
Revises: 71c1758295f4
Create Date: 2026-11-16 15:05:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1c4f0b7d920"
down_revision: str | None = "71c1758295f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: Tables that get ``created_at`` as well as ``updated_at`` (``riders`` and
#: ``drivers`` already had ``created_at``).
NEW_CREATED_AT = ("vehicles", "locations")

#: Every table that gains ``updated_at``.
NEW_UPDATED_AT = (
    "riders",
    "drivers",
    "vehicles",
    "locations",
    "driver_vehicles",
    "rides",
    "fares",
    "payments",
)

#: Tables whose trigger also manages ``created_at``.
WITH_CREATED_AT = ("riders", "drivers", "vehicles", "locations")

#: Best available historical substitute for each table's audit values. Used to
#: backfill existing rows instead of stamping the whole history with today.
BACKFILL = (
    # A vehicle exists from the moment it was first assigned to a driver.
    (
        "vehicles created_at",
        """
        UPDATE vehicles v
           SET created_at = COALESCE(
                   (SELECT min(dv.assigned_from) FROM driver_vehicles dv WHERE dv.vehicle_id = v.id),
                   now()
               )
        """,
    ),
    ("locations created_at", "UPDATE locations SET created_at = now()"),
    ("locations updated_at", "UPDATE locations SET updated_at = created_at"),
    ("riders updated_at", "UPDATE riders SET updated_at = created_at"),
    ("drivers updated_at", "UPDATE drivers SET updated_at = created_at"),
    (
        "rides updated_at",
        "UPDATE rides SET updated_at = COALESCE(end_time, start_time, accepted_at, requested_at)",
    ),
    ("fares updated_at", "UPDATE fares SET updated_at = computed_at"),
    ("payments updated_at", "UPDATE payments SET updated_at = transaction_time"),
    (
        "driver_vehicles updated_at",
        "UPDATE driver_vehicles SET updated_at = COALESCE(assigned_to, assigned_from)",
    ),
)

ROW_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_row_timestamps() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    ts timestamptz := COALESCE(
        NULLIF(current_setting('app.clock', true), '')::timestamptz,
        now()
    );
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.created_at IS NULL THEN
            NEW.created_at := ts;
        END IF;
        IF NEW.updated_at IS NULL THEN
            NEW.updated_at := ts;
        END IF;
    ELSIF NEW IS DISTINCT FROM OLD THEN
        NEW.updated_at := ts;
    END IF;
    RETURN NEW;
END;
$$
"""

UPDATED_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION audit_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    ts timestamptz := COALESCE(
        NULLIF(current_setting('app.clock', true), '')::timestamptz,
        now()
    );
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.updated_at IS NULL THEN
            NEW.updated_at := ts;
        END IF;
    ELSIF NEW IS DISTINCT FROM OLD THEN
        NEW.updated_at := ts;
    END IF;
    RETURN NEW;
END;
$$
"""


def upgrade() -> None:
    for table in NEW_CREATED_AT:
        op.add_column(table, sa.Column("created_at", sa.DateTime(timezone=True)))
    for table in NEW_UPDATED_AT:
        op.add_column(table, sa.Column("updated_at", sa.DateTime(timezone=True)))

    for _, statement in BACKFILL:
        op.execute(statement)
    # The two tables with no historical evidence fall back to "now" already.
    op.execute("UPDATE vehicles SET updated_at = created_at")

    for table in NEW_CREATED_AT:
        op.alter_column(table, "created_at", nullable=False)
    for table in NEW_UPDATED_AT:
        op.alter_column(table, "updated_at", nullable=False)

    op.execute(ROW_TRIGGER_FUNCTION)
    op.execute(UPDATED_TRIGGER_FUNCTION)

    for table in WITH_CREATED_AT:
        op.execute(
            f"CREATE TRIGGER trg_audit_timestamps "
            f"BEFORE INSERT OR UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION audit_row_timestamps()"
        )
    for table in ("driver_vehicles", "rides", "fares", "payments"):
        op.execute(
            f"CREATE TRIGGER trg_audit_updated_at "
            f"BEFORE INSERT OR UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION audit_updated_at()"
        )


def downgrade() -> None:
    for table in WITH_CREATED_AT:
        op.execute(f"DROP TRIGGER IF EXISTS trg_audit_timestamps ON {table}")
    for table in ("driver_vehicles", "rides", "fares", "payments"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_audit_updated_at ON {table}")
    op.execute("DROP FUNCTION IF EXISTS audit_row_timestamps()")
    op.execute("DROP FUNCTION IF EXISTS audit_updated_at()")

    for table in NEW_UPDATED_AT:
        op.drop_column(table, "updated_at")
    for table in NEW_CREATED_AT:
        op.drop_column(table, "created_at")

"""Sync database access for the simulator.

The simulator writes history in large batches, so it uses the sync psycopg
dialect and SQLAlchemy Core ``insert`` (never the ORM identity map).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy import Engine, create_engine, insert, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

engine: Engine = create_engine(settings.database_url, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)

#: Insert order matters only for deletes; TRUNCATE ... CASCADE handles the rest.
TABLES = (
    "ride_status_history",
    "ride_ratings",
    "payments",
    "fares",
    "rides",
    "driver_vehicles",
    "driver_locations_latest",
    "vehicles",
    "drivers",
    "riders",
    "locations",
)


def allocate_ids(session: Session, table: str, count: int) -> list[int]:
    """Reserve ``count`` primary keys from a table's sequence.

    Pre-allocating lets the simulator insert parents and children in one batch
    without a round trip per row, while keeping the sequence ahead of the data
    (so the API can keep inserting normally afterwards).
    """
    if count <= 0:
        return []
    rows = session.execute(
        text("SELECT nextval(pg_get_serial_sequence(:t, 'id')) FROM generate_series(1, :n)"),
        {"t": table, "n": count},
    ).scalars()
    return list(rows)


def insert_many(session: Session, table, rows: Sequence[dict], chunk: int = 10000) -> None:
    """Bulk load rows with ``COPY FROM STDIN``.

    COPY is ~6x faster than multi-row INSERT against the same database and is
    what makes a year of history practical. Ids are pre-allocated by the caller,
    so no RETURNING is needed.
    """
    if not rows:
        return
    columns = list(rows[0].keys())
    statement = f"COPY {table.name} ({', '.join(columns)}) FROM STDIN"
    raw = session.connection().connection.driver_connection
    with raw.cursor() as cursor:
        for start in range(0, len(rows), chunk):
            batch = rows[start : start + chunk]
            with cursor.copy(statement) as copy:
                for row in batch:
                    copy.write_row([row[column] for column in columns])


def truncate_all(session: Session) -> None:
    session.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    session.commit()


def set_clock(session: Session, at: datetime) -> None:
    """Pin the audit-timestamp clock for the current transaction.

    The ``app.clock`` GUC is what the ``audit_*`` triggers read, so a historical
    backfill can write rows with the timestamp of the simulated moment instead
    of the wall clock. ``is_local=true`` scopes it to the transaction: it dies on
    commit and can never leak into a later API request on a pooled connection.
    """
    session.execute(
        text("SELECT set_config('app.clock', :at, true)"), {"at": at.isoformat()}
    )


def table_counts(session: Session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in TABLES:
        counts[table] = int(session.execute(text(f"SELECT count(*) FROM {table}")).scalar() or 0)
    return counts


def is_seeded(session: Session) -> bool:
    return int(session.execute(text("SELECT count(*) FROM riders")).scalar() or 0) > 0


def chunked(items: Iterable, size: int) -> Iterable[list]:
    batch: list = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch

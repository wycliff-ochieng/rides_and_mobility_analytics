"""Unit tests for the pipeline contracts (no database needed)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from pipeline import extract
from pipeline.spec import BY_NAME, TABLES, predicate

UTC = timezone.utc
STAGING_SQL = (Path(__file__).parents[1] / "pipeline" / "staging.sql").read_text()


def table_block(name: str) -> str:
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS staging\.{name} \((.*?)\n\);",
        STAGING_SQL,
        re.DOTALL,
    )
    assert match, f"staging.sql has no table {name}"
    return match.group(1)


def test_every_spec_table_exists_in_staging_ddl():
    for spec in TABLES:
        table_block(spec.name)


def test_staging_columns_match_spec_order():
    for spec in TABLES:
        declared = [
            line.split()[0].strip(",")
            for line in table_block(spec.name).splitlines()
            if line.strip()
        ]
        assert tuple(declared) == spec.columns, spec.name


def test_append_only_tables_are_the_ones_without_updated_at():
    for spec in TABLES:
        assert spec.append_only is ("updated_at" not in spec.columns), spec.name


def test_first_run_has_no_lower_bound():
    rides = BY_NAME["rides"]
    until = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    assert predicate(rides, None, until) == (
        "\"updated_at\" <= '2026-11-16T12:00:00+00:00'"
    )


def test_incremental_run_is_bounded_on_both_sides():
    fares = BY_NAME["fares"]
    after = datetime(2026, 11, 15, 8, 30, tzinfo=UTC)
    until = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    assert predicate(fares, after, until) == (
        "\"updated_at\" > '2026-11-15T08:30:00+00:00' AND "
        "\"updated_at\" <= '2026-11-16T12:00:00+00:00'"
    )


def test_append_only_run_uses_strict_id_watermark_without_upper_bound():
    history = BY_NAME["ride_status_history"]
    until = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
    assert predicate(history, 41, until) == '"id" > 41'
    assert predicate(history, None, until) == "TRUE"


def test_watermark_round_trip_preserves_type():
    rides = BY_NAME["rides"]
    moment = datetime(2026, 11, 16, 9, 15, 12, tzinfo=UTC)

    stored = extract._serialise(moment)
    assert stored == "2026-11-16T09:15:12+00:00"
    assert extract._coerce(rides, stored) == moment

    history = BY_NAME["ride_status_history"]
    assert extract._coerce(history, extract._serialise(41)) == 41


def test_bronze_key_is_partitioned_by_day_and_run():
    run_id = extract.new_run_id(datetime(2026, 11, 16, 9, 15, 12, tzinfo=UTC))
    assert run_id.startswith("20261116T091512Z-")
    assert len(run_id.split("-")[1]) == 6


def test_every_table_is_extractable_and_named_once():
    names = [spec.name for spec in TABLES]
    assert len(names) == len(set(names))
    assert "driver_rating_stats" not in names  # a view, derived in dbt

"""Extract Postgres tables into S3 bronze as CSV.

One object per table per run:

    bronze/<table>/ingest_date=YYYY-MM-DD/run=<run_id>/<table>.csv

Tables with an ``updated_at`` column are extracted incrementally against a
watermark; append-only tables are extracted by ``id``. Watermarks live in one
JSON object in S3 and are only advanced after the batch has been loaded, so a
failed load is retried rather than silently skipped.
"""

from __future__ import annotations

import io
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

import psycopg

from pipeline.config import Config
from pipeline.spec import TABLES, TableSpec, predicate

UTC = timezone.utc


@dataclass(frozen=True)
class ExtractResult:
    table: str
    key: str
    rows: int
    watermark_before: object | None
    watermark_after: object | None


def new_run_id(now: datetime) -> str:
    return f"{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


# --------------------------------------------------------------------------- state


def load_state(s3, cfg: Config) -> dict:
    try:
        payload = s3.get_object(Bucket=cfg.bucket, Key=cfg.state_key)["Body"].read()
    except Exception as exc:  # noqa: BLE001 - only a missing key means "first run"
        if _is_missing(exc):
            return {"schema_version": 1, "tables": {}}
        raise
    return json.loads(payload)


def save_state(s3, cfg: Config, state: dict) -> None:
    s3.put_object(
        Bucket=cfg.bucket,
        Key=cfg.state_key,
        Body=json.dumps(state, indent=2, sort_keys=True).encode(),
        ContentType="application/json",
    )


def _is_missing(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not response:
        return False
    code = response.get("Error", {}).get("Code")
    return code in {"NoSuchKey", "404", "NotFound"}


def _coerce(spec: TableSpec, value):
    if value is None:
        return None
    return int(value) if spec.append_only else datetime.fromisoformat(value)


def _serialise(value) -> str | int | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else int(value)


# --------------------------------------------------------------------------- extract


def extract_all(
    src: psycopg.Connection,
    s3,
    cfg: Config,
    state: dict,
    run_id: str,
    until: datetime,
) -> tuple[list[ExtractResult], dict]:
    """Extract every table, returning results and the next watermark state."""
    pending = {"schema_version": 1, "tables": dict(state.get("tables", {}))}
    results: list[ExtractResult] = []

    for spec in TABLES:
        record = pending["tables"].get(spec.name) or {}
        after = _coerce(spec, record.get("value"))
        where = predicate(spec, after, until)

        with src.cursor() as cur:
            count = cur.execute(f'SELECT count(*) FROM "{spec.name}" WHERE {where}').fetchone()[0]
            if not count:
                continue
            highest = cur.execute(
                f'SELECT max("{spec.watermark}") FROM "{spec.name}" WHERE {where}'
            ).fetchone()[0]

            key = (
                f"{cfg.bronze_prefix}/{spec.name}/ingest_date={until:%Y-%m-%d}"
                f"/run={run_id}/{spec.name}.csv"
            )
            buffer = io.BytesIO()
            columns = ", ".join(f'"{column}"' for column in spec.columns)
            copy_sql = (
                f'COPY (SELECT {columns} FROM "{spec.name}" WHERE {where} '
                f'ORDER BY "{spec.watermark}") TO STDOUT WITH (FORMAT csv, HEADER true)'
            )
            with cur.copy(copy_sql) as copy:
                for chunk in copy:
                    buffer.write(chunk)

        s3.put_object(
            Bucket=cfg.bucket,
            Key=key,
            Body=buffer.getvalue(),
            ContentType="text/csv",
        )
        results.append(
            ExtractResult(
                table=spec.name,
                key=key,
                rows=int(count),
                watermark_before=after,
                watermark_after=highest,
            )
        )
        pending["tables"][spec.name] = {
            "column": spec.watermark,
            "value": _serialise(highest),
        }

    _write_manifest(s3, cfg, run_id, until, results)
    return results, pending


def _write_manifest(
    s3, cfg: Config, run_id: str, until: datetime, results: list[ExtractResult]
) -> None:
    manifest = {
        "run_id": run_id,
        "extracted_at": until.isoformat(),
        "tables": [
            {
                "table": result.table,
                "key": result.key,
                "rows": result.rows,
                "watermark_before": _serialise(result.watermark_before),
                "watermark_after": _serialise(result.watermark_after),
            }
            for result in results
        ],
    }
    s3.put_object(
        Bucket=cfg.bucket,
        Key=f"{cfg.bronze_prefix}/_manifests/{run_id}.json",
        Body=json.dumps(manifest, indent=2).encode(),
        ContentType="application/json",
    )


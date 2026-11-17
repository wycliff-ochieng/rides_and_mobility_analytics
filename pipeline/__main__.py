"""Medallion pipeline entry point: Postgres -> S3 bronze -> Redshift staging."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

import psycopg

from pipeline import config, extract, load

UTC = timezone.utc


def run() -> int:
    cfg = config.load()
    started = datetime.now(UTC)
    run_id = extract.new_run_id(started)
    s3 = cfg.client("s3")

    state = extract.load_state(s3, cfg)
    with psycopg.connect(cfg.source_url) as src:
        # One snapshot for every table in this run.
        src.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        results, pending = extract.extract_all(src, s3, cfg, state, run_id, started)
        src.rollback()

    if not results:
        print(f"run {run_id}: nothing new since the stored watermarks")
        return 0

    loaded = load.load_all(cfg, results)
    # Only now is it safe to move the watermarks forward.
    extract.save_state(s3, cfg, pending)

    print(f"run {run_id}  (until {started.isoformat()})")
    print(f"{'table':<24}{'rows':>8}  {'loaded':>8}  key")
    for result, (_, _, rows_loaded) in zip(results, loaded, strict=True):
        print(
            f"{result.table:<24}{result.rows:>8}  {rows_loaded:>8}  {result.key}"
        )
    print(f"total: {sum(r.rows for r in results):,} rows")
    return 0


def status() -> int:
    cfg = config.load()
    state = extract.load_state(cfg.client("s3"), cfg)
    counts = load.staged_counts(cfg)

    print(f"bucket s3://{cfg.bucket}  state {cfg.state_key}")
    print(f"{'table':<24}{'watermark':<26}{'value':<28}{'staged':>8}")
    for spec in extract.TABLES:
        record = state.get("tables", {}).get(spec.name) or {}
        print(
            f"{spec.name:<24}{spec.watermark:<26}"
            f"{str(record.get('value')):<28}{counts.get(spec.name, -1):>8}"
        )
    print(f"{'_load_log':<24}{'':<26}{'':<28}{counts.get('_load_log', -1):>8}")
    return 0


def dbt_env() -> int:
    """Print shell exports for dbt; the cluster's host port is dynamic."""
    import shlex

    cfg = config.load()
    host, port, _ = config.redshift_endpoint(cfg)
    values = {
        "DBT_HOST": host,
        "DBT_PORT": str(port),
        "DBT_USER": cfg.db_user,
        "DBT_PASSWORD": config.redshift_password(),
        "DBT_DBNAME": cfg.db_name,
    }
    for name, value in values.items():
        print(f"export {name}={shlex.quote(value)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pipeline")
    parser.add_argument(
        "command", choices=("run", "status", "dbt-env"), nargs="?", default="run"
    )
    args = parser.parse_args(argv)
    return {"run": run, "status": status, "dbt-env": dbt_env}[args.command]()


if __name__ == "__main__":
    sys.exit(main())

"""Command line interface.

    python -m simulator seed      --riders 5000 --drivers 1000 --months 12
    python -m simulator backfill  --months 12 --riders 5000 --drivers 1000
    python -m simulator live      --acceleration 60
    python -m simulator reset
    python -m simulator stats
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from sqlalchemy import text

from app.config import settings
from simulator import db
from simulator.engine import SimConfig, TrafficSimulator


def _add_data_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--seed", type=int, default=settings.sim_seed, help="random seed")
    parser.add_argument("--riders", type=int, default=settings.sim_riders)
    parser.add_argument("--drivers", type=int, default=settings.sim_drivers)
    parser.add_argument("--months", type=int, default=settings.sim_months)
    parser.add_argument(
        "--bucket-minutes", type=int, default=10, help="simulation step size"
    )
    parser.add_argument(
        "--demand-scale",
        type=float,
        default=1.0,
        help="multiples the baseline request rate (1.0 = ~70 requests/1000 riders/hour)",
    )
    parser.add_argument(
        "--locations-per-city", type=int, default=250, help="size of the address pool"
    )
    parser.add_argument("--reset", action="store_true", help="truncate before generating")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="simulator", description="RideWave traffic simulator")
    sub = parser.add_subparsers(dest="command", required=True)

    seed = sub.add_parser("seed", help="create locations, riders, drivers and vehicles")
    _add_data_args(seed)

    backfill = sub.add_parser("backfill", help="generate historical ride activity")
    _add_data_args(backfill)

    live = sub.add_parser("live", help="generate live traffic through the API")
    live.add_argument("--acceleration", type=float, default=settings.sim_acceleration)
    live.add_argument("--api-url", default=settings.sim_api_url)
    live.add_argument("--metrics-port", type=int, default=settings.sim_metrics_port)
    live.add_argument("--concurrency", type=int, default=settings.sim_live_concurrency)
    live.add_argument("--seed", type=int, default=settings.sim_seed)
    live.add_argument("--riders", type=int, default=settings.sim_riders)
    live.add_argument("--drivers", type=int, default=settings.sim_drivers)

    sub.add_parser("reset", help="truncate all OLTP data")
    sub.add_parser("stats", help="print row counts")

    return parser


def _config(args: argparse.Namespace) -> SimConfig:
    return SimConfig(
        seed=args.seed,
        riders=args.riders,
        drivers=args.drivers,
        months=args.months,
        bucket_minutes=args.bucket_minutes,
        requests_per_1000_riders_hour=70.0 * args.demand_scale,
        locations_per_city=args.locations_per_city,
        end=datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0),
    )


def _summary(snapshot: dict) -> str:
    order = (
        "rides_in_database",
        "rides_requested",
        "rides_completed",
        "rides_cancelled",
        "cancel_rate",
        "completion_rate",
        "no_driver",
        "dispatch_no_supply",
        "dispatch_declined_or_busy",
        "payments_captured",
        "payments_failed",
        "payments_refunded",
        "ratings",
        "vehicle_swaps",
        "write_seconds",
    )
    lines = ["=" * 62, "simulation summary", "-" * 62]
    for key in order:
        if key in snapshot:
            lines.append(f"  {key:<22} {snapshot[key]}")
    lines.append("=" * 62)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    with db.SessionLocal() as session:
        if args.command == "reset":
            db.truncate_all(session)
            print("truncated all OLTP tables")
            return 0

        if args.command == "stats":
            for table, count in db.table_counts(session).items():
                print(f"  {table:<24} {count:>12,}")
            return 0

        if args.command == "live":
            from simulator.live import LiveSimulator

            simulator = LiveSimulator(
                api_url=args.api_url,
                acceleration=args.acceleration,
                seed=args.seed,
                concurrency=args.concurrency,
                metrics_port=args.metrics_port,
            )
            import asyncio

            try:
                asyncio.run(simulator.run())
            except KeyboardInterrupt:
                print("\n[live] stopped")
            return 0

        if args.command == "seed" and not args.reset and db.is_seeded(session):
            print("database already seeded; pass --reset to start over")
            return 0

        if args.command == "backfill" and not args.reset and db.is_seeded(session):
            existing = int(session.execute(text("SELECT count(*) FROM rides")).scalar() or 0)
            print(
                f"database already has data ({existing:,} rides); "
                "pass --reset to regenerate from scratch"
            )
            return 1

        if args.reset:
            db.truncate_all(session)

        config = _config(args)
        simulator = TrafficSimulator(session, config)

        if args.command == "seed":
            simulator.seed_static()
            print(f"seeded {config.riders} riders, {config.drivers} drivers across 8 cities")
            for table, count in db.table_counts(session).items():
                print(f"  {table:<24} {count:>12,}")
            return 0

        # backfill
        snapshot = simulator.run()
        print(_summary(snapshot))
        print("row counts:")
        for table, count in db.table_counts(session).items():
            print(f"  {table:<24} {count:>12,}")
        return 0


if __name__ == "__main__":
    sys.exit(main())

"""Boot Metabase, connect it to the warehouse, and build the operations dashboard.

The Redshift emulator is reachable on the docker bridge at the address and port
returned by ``DescribeClusters``, so both are resolved at run time rather than
hardcoded. Re-running is safe: setup, the database connection, the cards and the
dashboard are all found-or-created by name.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline import config  # noqa: E402  (path set up above)

IMAGE = os.environ.get("METABASE_IMAGE", "metabase/metabase:v0.50.21")
CONTAINER = os.environ.get("METABASE_CONTAINER", "ridewave-metabase")
VOLUME = os.environ.get("METABASE_VOLUME", "ridewave_metabase")
PORT = int(os.environ.get("METABASE_PORT", "3000"))
BASE = f"http://localhost:{PORT}"

ADMIN_EMAIL = os.environ.get("METABASE_ADMIN_EMAIL", "analyst@ridewave.local")
ADMIN_PASSWORD = os.environ.get("METABASE_ADMIN_PASSWORD", "RideWave-Analytics-2026")
SITE_NAME = "RideWave Operations"

DASHBOARD = "RideWave operations"

CARDS: list[dict] = [
    {
        "name": "Rides per day",
        "display": "line",
        "query": """
            select requested_date,
                   sum(requested_rides) as requested,
                   sum(completed_rides) as completed
            from gold.agg_daily_rides
            group by 1
            order by 1
        """,
    },
    {
        "name": "Gross revenue per day",
        "display": "bar",
        "query": """
            select requested_date,
                   round(sum(gross_revenue), 2) as gross_revenue
            from gold.agg_daily_rides
            group by 1
            order by 1
        """,
    },
    {
        "name": "Completion rate by city",
        "display": "bar",
        "query": """
            select pickup_city,
                   sum(completed_rides) as completed,
                   sum(requested_rides) as requested,
                   round(sum(completed_rides) * 1.0 / nullif(sum(requested_rides), 0), 4)
                       as completion_rate
            from gold.agg_daily_rides
            group by 1
            order by 4 desc
        """,
    },
    {
        "name": "Cancellation reasons",
        "display": "bar",
        "query": """
            select cancel_reason,
                   sum(cancelled_rides) as cancellations
            from gold.agg_cancellations
            group by 1
            order by 2 desc
        """,
    },
    {
        "name": "Demand by hour of day",
        "display": "bar",
        "query": """
            select requested_hour,
                   sum(requested_rides) as requested,
                   round(avg(avg_surge_multiplier), 3) as avg_surge
            from gold.agg_hourly_demand
            group by 1
            order by 1
        """,
    },
    {
        "name": "Top drivers by earnings",
        "display": "table",
        "query": """
            select d.name as driver,
                   p.completed_rides,
                   p.cancelled_rides,
                   round(p.gross_earnings, 2) as gross_earnings,
                   p.avg_rating
            from gold.agg_driver_performance p
            join gold.dim_drivers d on d.driver_id = p.driver_id
            order by p.gross_earnings desc
            limit 25
        """,
    },
    {
        "name": "Payment attempts by outcome",
        "display": "bar",
        "query": """
            select payment_method,
                   sum(case when payment_status = 'captured' then 1 else 0 end) as captured,
                   sum(case when payment_status = 'failed' then 1 else 0 end) as failed,
                   sum(case when payment_status = 'refunded' then 1 else 0 end) as refunded
            from gold.fct_payment_attempts
            group by 1
            order by 1
        """,
    },
]


# --------------------------------------------------------------------------- http


def call(method: str, path: str, payload: dict | None = None, session: str | None = None):
    body = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(
        f"{BASE}{path}",
        data=body,
        method=method,
        headers={
            "Content-Type": "application/json",
            **({"X-Metabase-Session": session} if session else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()
        raise SystemExit(f"{method} {path} -> {exc.code}: {detail}") from exc


def wait_for_health(timeout_seconds: int = 240) -> None:
    deadline = time.time() + timeout_seconds
    print(f"waiting for metabase on {BASE} ...", flush=True)
    while time.time() < deadline:
        try:
            call("GET", "/api/health")
            return
        except (SystemExit, OSError):
            # The JVM resets connections while it boots; keep waiting.
            time.sleep(3)
    raise SystemExit("metabase did not become healthy in time; check `docker logs ridewave-metabase`")


# --------------------------------------------------------------------------- container


def running(name: str) -> bool:
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", name],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


def ensure_container(network: str) -> None:
    if running(CONTAINER):
        return
    exists = subprocess.run(
        ["docker", "inspect", CONTAINER], capture_output=True, text=True
    ).returncode == 0
    if exists:
        subprocess.run(["docker", "start", CONTAINER], check=True)
        return
    subprocess.run(
        [
            "docker", "run", "-d",
            "--name", CONTAINER,
            "--network", network,
            "-p", f"{PORT}:3000",
            "-v", f"{VOLUME}:/metabase-data",
            "-e", "MB_DB_FILE=/metabase-data/metabase.db",
            "-e", "MB_ANON_TRACKING_ENABLED=false",
            IMAGE,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def docker_network(name: str) -> str:
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}", name],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


# --------------------------------------------------------------------------- provision


def ensure_session() -> str:
    properties = call("GET", "/api/session/properties")
    if properties.get("has-user-setup"):
        return call(
            "POST", "/api/session", {"username": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
        )["id"]
    token = properties.get("setup-token")
    if not token:
        raise SystemExit("metabase is already set up but login failed; check METABASE_ADMIN_*")
    result = call(
        "POST",
        "/api/setup",
        {
            "token": token,
            "user": {
                "first_name": "RideWave",
                "last_name": "Analyst",
                "email": ADMIN_EMAIL,
                "password": ADMIN_PASSWORD,
                "site_name": SITE_NAME,
            },
            "prefs": {"site_name": SITE_NAME, "allow_tracking": False},
        },
    )
    print(f"created metabase admin {ADMIN_EMAIL}")
    return result["id"]


def ensure_database(session: str, host: str, port: int, cfg: config.Config) -> int:
    payload = {
        "name": "RideWave Warehouse",
        "engine": "postgres",
        "details": {
            "host": host,
            "port": port,
            "dbname": cfg.db_name,
            "user": cfg.db_user,
            "password": config.redshift_password(),
            "ssl": False,
        },
        "is_full_sync": True,
        "auto_run_queries": True,
    }
    existing = {db["name"]: db["id"] for db in call("GET", "/api/database", session=session)["data"]}
    if "RideWave Warehouse" in existing:
        # The emulator can hand out a new bridge address or port after a restart,
        # so an existing connection is refreshed rather than assumed correct.
        database_id = existing["RideWave Warehouse"]
        call("PUT", f"/api/database/{database_id}", payload, session=session)
        return database_id
    database = call("POST", "/api/database", payload, session=session)
    print(f"connected database 'RideWave Warehouse' -> {host}:{port}/{cfg.db_name}")
    return database["id"]


def ensure_cards(session: str, database_id: int) -> list[int]:
    existing = {card["name"]: card["id"] for card in call("GET", "/api/card", session=session)}
    ids = []
    for card in CARDS:
        if card["name"] in existing:
            ids.append(existing[card["name"]])
            continue
        created = call(
            "POST",
            "/api/card",
            {
                "name": card["name"],
                "display": card["display"],
                "dataset_query": {
                    "database": database_id,
                    "type": "native",
                    "native": {"query": card["query"].strip(), "template-tags": {}},
                },
                "visualization_settings": {},
            },
            session=session,
        )
        print(f"created question '{card['name']}'")
        ids.append(created["id"])
    return ids


def ensure_dashboard(session: str, card_ids: list[int]) -> int:
    existing = {d["name"]: d["id"] for d in call("GET", "/api/dashboard", session=session)}
    if DASHBOARD in existing:
        dashboard_id = existing[DASHBOARD]
    else:
        dashboard_id = call("POST", "/api/dashboard", {"name": DASHBOARD}, session=session)["id"]
        print(f"created dashboard '{DASHBOARD}'")

    payload = call("GET", f"/api/dashboard/{dashboard_id}", session=session)
    dashcards = payload.get("dashcards") or []
    if isinstance(dashcards, dict):
        dashcards = list(dashcards.values())
    present = {dashcard["card_id"] for dashcard in dashcards}

    # Metabase 0.50 edits layout through PUT /api/dashboard/:id with the whole
    # dashcard list; the old POST /:id/cards endpoint is gone.
    keys = ("id", "card_id", "row", "col", "size_x", "size_y", "parameter_mappings",
            "visualization_settings")
    layout = [{k: dashcard[k] for k in keys if k in dashcard} for dashcard in dashcards]
    added = 0
    for index, card_id in enumerate(card_ids):
        if card_id in present:
            continue
        row, column = divmod(index, 2)
        layout.append(
            {
                "id": -1 - added,
                "card_id": card_id,
                "row": row * 6,
                "col": column * 9,
                "size_x": 9,
                "size_y": 6,
                "parameter_mappings": [],
                "visualization_settings": {},
            }
        )
        added += 1

    if added:
        call("PUT", f"/api/dashboard/{dashboard_id}", {"dashcards": layout}, session=session)
        print(f"placed {added} card(s) on '{DASHBOARD}'")
    return dashboard_id


def main() -> int:
    cfg = config.load()
    host, port, _ = config.redshift_endpoint(cfg)
    ensure_container(docker_network("floci"))
    wait_for_health()
    session = ensure_session()
    database_id = ensure_database(session, host, port, cfg)
    card_ids = ensure_cards(session, database_id)
    dashboard_id = ensure_dashboard(session, card_ids)
    print(f"\nMetabase: {BASE}/dashboard/{dashboard_id}")
    print(f"login:    {ADMIN_EMAIL} / {ADMIN_PASSWORD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

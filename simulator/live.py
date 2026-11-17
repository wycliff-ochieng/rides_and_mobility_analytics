"""Live traffic against the running API.

The clock is accelerated: by default one real second is one simulated minute.
Each simulated minute is converted into Poisson ride arrivals per city, and each
ride is driven through the real HTTP API (request → accept → start → complete →
pay → rate), so this exercises the same code path a mobile client would.

Because trips take simulated time, the runner sleeps ``simulated / acceleration``
real seconds between the start and completion of each ride; that keeps drivers
genuinely busy and makes the surge/dispatch behaviour realistic.
"""

from __future__ import annotations

import asyncio
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import text

from app.cities import CITIES
from app.pricing import estimate_duration_minutes, road_distance_miles
from simulator import db
from simulator.demand import city_weights, expected_requests, poisson
from simulator.engine import SimConfig, TrafficSimulator
from simulator.metrics import Metrics

UTC = timezone.utc


class LiveSimulator:
    def __init__(
        self,
        *,
        api_url: str,
        acceleration: float = 60.0,
        seed: int = 42,
        concurrency: int = 32,
        metrics_port: int = 9101,
        cancel_probability: float = 0.08,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.acceleration = max(1.0, acceleration)
        self.seed = seed
        self.rng = random.Random(seed)
        self.concurrency = concurrency
        self.metrics_port = metrics_port
        self.cancel_probability = cancel_probability
        self.metrics = Metrics()
        self.sim_now = datetime.now(UTC)
        self.semaphore = asyncio.Semaphore(concurrency)

        self.rider_ids: list[int] = []
        self.driver_ids: list[int] = []
        self.locations_by_city: dict[str, list[tuple[int, float, float]]] = {}
        self.pool: dict[str, list[dict]] = {city: [] for city in CITIES}
        self.busy_drivers: set[int] = set()
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------
    # Bootstrapping
    # ------------------------------------------------------------------
    def ensure_seeded(self, riders: int, drivers: int) -> None:
        with db.SessionLocal() as session:
            if db.is_seeded(session):
                return
            print(f"[live] seeding {riders} riders / {drivers} drivers", flush=True)
            simulator = TrafficSimulator(
                session,
                SimConfig(riders=riders, drivers=drivers, months=12, end=self.sim_now),
            )
            simulator.seed_static()

    def load_pools(self) -> None:
        with db.SessionLocal() as session:
            self.rider_ids = list(
                session.execute(text("SELECT id FROM riders ORDER BY random() LIMIT 5000")).scalars()
            )
            self.driver_ids = list(
                session.execute(
                    text("SELECT id FROM drivers WHERE status <> 'suspended' ORDER BY random() LIMIT 5000")
                ).scalars()
            )
            rows = session.execute(
                text("SELECT id, city, latitude, longitude FROM locations")
            ).all()
            for row in rows:
                self.locations_by_city.setdefault(row.city, []).append(
                    (row.id, float(row.latitude), float(row.longitude))
                )

    async def refresh_drivers(self, client: httpx.AsyncClient) -> None:
        try:
            response = await client.get("/drivers", params={"status": "available", "limit": 500})
        except httpx.HTTPError:
            return
        if response.status_code != 200:
            return
        pool: dict[str, list[dict]] = {city: [] for city in CITIES}
        for driver in response.json():
            if driver["id"] in self.busy_drivers or not driver.get("city"):
                continue
            pool.setdefault(driver["city"], []).append(driver)
        for city in pool:
            self.rng.shuffle(pool[city])
        self.pool = pool
        self.metrics.gauge("active_drivers", sum(len(v) for v in pool.values()))

    # ------------------------------------------------------------------
    # Ride flow
    # ------------------------------------------------------------------
    def _acquire_driver(self, city: str) -> dict | None:
        pool = self.pool.get(city) or []
        while pool:
            driver = pool.pop()
            if driver["id"] not in self.busy_drivers:
                self.busy_drivers.add(driver["id"])
                return driver
        return None

    def _release_driver(self, driver_id: int) -> None:
        self.busy_drivers.discard(driver_id)

    async def _post(self, client: httpx.AsyncClient, path: str, payload: dict, **kwargs):
        return await client.post(path, json=payload, **kwargs)

    async def run_ride(self, client: httpx.AsyncClient, city: str) -> None:
        async with self.semaphore:
            self.metrics.incr("rides_requested")
            locations = self.locations_by_city.get(city) or []
            if len(locations) < 2:
                return
            pickup, dropoff = self.rng.sample(locations, k=2)
            rider_id = self.rng.choice(self.rider_ids)

            requested = await self._post(
                client,
                "/rides",
                {
                    "rider_id": rider_id,
                    "pickup_location_id": pickup[0],
                    "dropoff_location_id": dropoff[0],
                },
            )
            if requested.status_code != 201:
                self.metrics.incr("ride_requests_rejected")
                return
            ride = requested.json()
            ride_id = ride["id"]
            distance = road_distance_miles(pickup[1], pickup[2], dropoff[1], dropoff[2])

            if self.rng.random() < self.cancel_probability:
                await asyncio.sleep(self.rng.uniform(0.5, 3.0) * 60 / self.acceleration)
                await self._post(
                    client,
                    f"/rides/{ride_id}/cancel",
                    {"cancelled_by": "rider", "cancel_reason": "rider_cancelled"},
                )
                self.metrics.incr("rides_cancelled")
                return

            driver = self._acquire_driver(city)
            if driver is None:
                await self._post(
                    client,
                    f"/rides/{ride_id}/cancel",
                    {"cancelled_by": "system", "cancel_reason": "no_driver_available"},
                )
                self.metrics.incr("rides_no_driver")
                self.metrics.incr("rides_cancelled")
                return

            try:
                accepted = await self._post(
                    client, f"/rides/{ride_id}/accept", {"driver_id": driver["id"]}
                )
                if accepted.status_code != 200:
                    await self._post(
                        client,
                        f"/rides/{ride_id}/cancel",
                        {"cancelled_by": "system", "cancel_reason": "no_driver_available"},
                    )
                    self.metrics.incr("rides_cancelled")
                    return

                await asyncio.sleep(self.rng.uniform(2, 6) * 60 / self.acceleration)
                started = await self._post(client, f"/rides/{ride_id}/start", {})
                if started.status_code != 200:
                    self.metrics.incr("ride_flow_errors")
                    return

                duration = estimate_duration_minutes(distance, city, self.sim_now)
                await asyncio.sleep(max(0.2, duration * 60 / self.acceleration))
                completed = await self._post(
                    client, f"/rides/{ride_id}/complete", {"distance_miles": round(distance, 2)}
                )
                if completed.status_code != 200:
                    self.metrics.incr("ride_flow_errors")
                    return
                self.metrics.incr("rides_completed")

                method = self.rng.choices(["card", "wallet", "cash"], weights=[0.62, 0.22, 0.16])[0]
                tip = 0.0
                if self.rng.random() < 0.7:
                    tip = round(ride["fare"]["total_fare"] * self.rng.uniform(0.02, 0.25), 2)
                payment = await self._post(
                    client,
                    f"/rides/{ride_id}/payment",
                    {"payment_method": method, "tip_amount": tip},
                    headers={"Idempotency-Key": f"live-{ride_id}-{uuid.uuid4().hex[:12]}"},
                )
                if payment.status_code == 201:
                    self.metrics.incr("payments_captured")
                elif payment.status_code == 402:
                    self.metrics.incr("payments_failed")
                else:
                    self.metrics.incr("payment_errors")

                if self.rng.random() < 0.7:
                    rating = min(
                        5, max(1, int(round(self.rng.gauss(4.4, 0.7))))
                    )
                    await self._post(
                        client,
                        f"/rides/{ride_id}/rating",
                        {"rider_id": rider_id, "rating_for_driver": rating},
                    )
                    self.metrics.incr("ratings")
            finally:
                self._release_driver(driver["id"])

    # ------------------------------------------------------------------
    # Clock
    # ------------------------------------------------------------------
    async def drive_shifts(self, client: httpx.AsyncClient) -> None:
        """Occasionally toggle a driver online/offline so status churns."""
        for _ in range(3):
            if not self.driver_ids:
                return
            driver_id = self.rng.choice(self.driver_ids)
            status = "online" if self.rng.random() < 0.5 else "offline"
            await self._post(client, f"/drivers/{driver_id}/status", {"status": status})

    async def run(self) -> None:
        self.ensure_seeded(5000, 1000)
        self.load_pools()
        if not self.rider_ids:
            raise RuntimeError("no riders in the database; run `make seed` first")

        if self.metrics_port:
            start_metrics_server(self.metrics, self.metrics_port)
            print(
                f"[live] metrics on http://localhost:{self.metrics_port}/metrics", flush=True
            )

        print(
            f"[live] api={self.api_url} acceleration={self.acceleration}x "
            f"riders={len(self.rider_ids)} drivers={len(self.driver_ids)}",
            flush=True,
        )

        last_refresh = 0.0
        last_shift = 0.0
        last_report = 0.0
        started = time.monotonic()

        async with httpx.AsyncClient(base_url=self.api_url, timeout=30.0) as client:
            await self.refresh_drivers(client)
            while True:
                tick_started = time.monotonic()
                self.sim_now += timedelta(seconds=self.acceleration)
                self.metrics.sim_now = self.sim_now.isoformat()

                if tick_started - last_refresh >= 5:
                    await self.refresh_drivers(client)
                    last_refresh = tick_started

                if tick_started - last_shift >= 30:
                    await self.drive_shifts(client)
                    last_shift = tick_started

                self._schedule(client)
                self.metrics.gauge(
                    "rides_per_min",
                    self.metrics.counters["rides_completed"]
                    / max(1e-6, (time.monotonic() - started) / 60.0)
                    / max(1.0, self.acceleration / 60.0),
                )

                if tick_started - last_report >= 10:
                    last_report = tick_started
                    self._report()

                elapsed = time.monotonic() - tick_started
                await asyncio.sleep(max(0.0, 1.0 - elapsed))

    def _schedule(self, client: httpx.AsyncClient) -> None:
        # If the backlog is deep, shed arrivals rather than queueing forever:
        # the API is the bottleneck, not the arrival process.
        if len(self._tasks) >= self.concurrency * 2:
            self.metrics.incr("arrivals_dropped", 1)
            return

        bucket_hours = self.acceleration / 3600.0
        for city, weight in city_weights().items():
            lam = expected_requests(
                seed=self.seed,
                when_utc=self.sim_now,
                city_name=city,
                active_riders=int(len(self.rider_ids) * weight),
                requests_per_1000_riders_hour=70.0,
                bucket_hours=bucket_hours,
            )
            for _ in range(poisson(self.rng, lam)):
                task = asyncio.create_task(self.run_ride(client, city))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    def _report(self) -> None:
        snapshot = self.metrics.snapshot()
        print(
            f"[live] sim={str(snapshot['sim_time'])[:16]} "
            f"requested={snapshot['rides_requested']} "
            f"completed={snapshot['rides_completed']} "
            f"cancelled={snapshot['rides_cancelled']} "
            f"capture_fail={snapshot['payments_failed']} "
            f"online={snapshot['active_drivers']}",
            flush=True,
        )


def start_metrics_server(metrics: Metrics, port: int) -> None:
    app = FastAPI(title="RideWave simulator metrics")

    @app.get("/metrics", response_class=PlainTextResponse)
    async def prometheus() -> str:
        return metrics.prometheus()

    @app.get("/stats")
    async def stats() -> dict:
        return metrics.snapshot()

    @app.get("/health", response_class=Response)
    async def health() -> Response:
        return Response(status_code=200)

    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="sim-metrics")
    thread.start()

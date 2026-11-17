"""Historical traffic generation.

The simulator is a discrete-event model of a ride-sharing marketplace:

* **Signups** — riders and drivers join over time.
* **Supply** — every driver works recurring shifts in their home city.
* **Demand** — Poisson arrivals scaled by an hour-of-day curve, weekday effects,
  seasonality, per-city weights and deterministic day-to-day noise.
* **Matching** — riders request, drivers accept or ignore, rides complete,
  drivers cancel occasionally and payment fails ~3% of the time.
* **Uneven quality** — each driver has a hidden quality score that drifts, and
  the rating they receive is sampled around it, so rating trends are real.
* **Vehicle swaps** — drivers switch cars, closing the old assignment so the
  ride's frozen ``vehicle_id`` and the assignment history diverge correctly.

Data is written with a sync session in bulk batches (pre-allocated ids), which
is what makes generating a year of history practical.
"""

from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.cities import CITIES, CITY_UTC_OFFSET
from app.config import settings
from app.enums import (
    CancelledBy,
    DriverStatus,
    PaymentMethod,
    PaymentStatus,
    RideStatus,
    ensure_transition,
)
from app.gateway import authorise
from app.models import Driver, DriverLocationLatest, DriverVehicle, Fare, Location, Payment, Ride
from app.models import RideRating, RideStatusHistory, Rider, Vehicle
from app.pricing import estimate_duration_minutes, quote_fare, road_distance_miles
from app.surge import compute_multiplier
from simulator import db
from simulator.catalog import license_plate, person_name, pick_vehicle, vehicle_year
from simulator.demand import (
    city_weights,
    demand_multiplier,
    expected_requests,
    local_time,
    poisson,
)
from simulator.geo import generate_addresses
from simulator.metrics import Metrics

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

PAYMENT_MIX = (
    (PaymentMethod.CARD, 0.62),
    (PaymentMethod.WALLET, 0.22),
    (PaymentMethod.CASH, 0.16),
)


@dataclass
class SimConfig:
    seed: int = 42
    riders: int = 5000
    drivers: int = 1000
    months: int = 12
    bucket_minutes: int = 10
    requests_per_1000_riders_hour: float = 70.0
    locations_per_city: int = 250
    vehicle_swap_probability_per_month: float = 0.12
    late_rating_probability: float = 0.15
    verbose: bool = True
    end: datetime = field(
        default_factory=lambda: datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    )

    @property
    def start(self) -> datetime:
        return self.end - timedelta(days=round(self.months * 30.44))

    @property
    def bucket(self) -> timedelta:
        return timedelta(minutes=self.bucket_minutes)


@dataclass
class RiderSim:
    id: int
    city: str
    created_at: datetime
    busy_until: datetime = EPOCH


@dataclass
class DriverSim:
    index: int
    id: int
    city: str
    created_at: datetime
    quality: float
    make: str
    model: str
    vehicle_id: int
    shift_start_hour: int
    shift_hours: float
    workdays: frozenset[int]
    next_swap_at: datetime
    status: str = DriverStatus.OFFLINE.value
    busy_until: datetime = EPOCH
    shift_end: datetime = EPOCH
    pending_offline: bool = False
    vehicle_assigned_from: datetime = EPOCH


@dataclass
class RideRecord:
    rider_id: int
    pickup_location_id: int
    dropoff_location_id: int
    requested_at: datetime
    status: str
    driver_id: int | None = None
    vehicle_id: int | None = None
    accepted_at: datetime | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    distance_miles: Decimal | None = None
    cancel_reason: str | None = None
    cancelled_by: str | None = None
    fare: dict | None = None
    payments: list[dict] = field(default_factory=list)
    rating: dict | None = None
    history: list[tuple[str, datetime]] = field(default_factory=list)


class TrafficSimulator:
    def __init__(self, session: Session, config: SimConfig) -> None:
        self.session = session
        self.config = config
        self.rng = random.Random(config.seed)
        self.metrics = Metrics()

        self.riders: list[RiderSim] = []
        self.drivers: list[DriverSim] = []
        self.riders_by_city: dict[str, list[RiderSim]] = {city: [] for city in CITIES}
        self.drivers_by_city: dict[str, list[DriverSim]] = {city: [] for city in CITIES}
        self.available: dict[str, set[int]] = {city: set() for city in CITIES}
        self.locations_by_city: dict[str, list[dict]] = {city: [] for city in CITIES}

        self._events: list[tuple[datetime, int, int, datetime]] = []
        self._pending: list[RideRecord] = []
        self._used_plates: set[str] = set()
        self._signup_queue: list[tuple[datetime, str, int]] = []
        self._signup_pointer = 0
        self._active_riders: dict[str, int] = {city: 0 for city in CITIES}
        self._request_window: dict[str, list[datetime]] = {city: [] for city in CITIES}
        self._surge_cache: dict[tuple[str, int], Decimal] = {}
        self._last_local_date: dict[str, date] = {}
        self._last_day_log: date | None = None
        self._flush_seconds = 0.0

    # ------------------------------------------------------------------
    # Seeding
    # ------------------------------------------------------------------
    def seed_static(self) -> None:
        """Create locations, riders, drivers, vehicles and assignments."""
        cfg = self.config
        self._seed_locations()
        self._seed_riders()
        self._seed_drivers()
        self.session.commit()

    def _seed_locations(self) -> None:
        existing = int(self.session.execute(text("SELECT count(*) FROM locations")).scalar() or 0)
        if existing:
            rows = self.session.execute(text("SELECT id, city, latitude, longitude FROM locations"))
            for row in rows:
                self.locations_by_city.setdefault(row.city, []).append(
                    {"id": row.id, "latitude": float(row.latitude), "longitude": float(row.longitude)}
                )
            return

        ids = db.allocate_ids(self.session, "locations", len(CITIES) * self.config.locations_per_city)
        rows: list[dict] = []
        cursor = 0
        for city in CITIES.values():
            addresses = generate_addresses(city, self.config.locations_per_city, self.rng)
            for address in addresses:
                address["id"] = ids[cursor]
                address["created_at"] = self.config.start
                address["updated_at"] = self.config.start
                cursor += 1
                rows.append(address)
                self.locations_by_city[city.name].append(
                    {
                        "id": address["id"],
                        "latitude": address["latitude"],
                        "longitude": address["longitude"],
                    }
                )
        db.insert_many(self.session, Location.__table__, rows)
        self.session.commit()

    def _seed_riders(self) -> None:
        cfg = self.config
        weights = city_weights()
        cities = list(weights)
        weights = [weights[c] for c in cities]

        ids = db.allocate_ids(self.session, "riders", cfg.riders)
        span = (cfg.end - cfg.start).total_seconds()
        rows: list[dict] = []
        for i, rider_id in enumerate(ids):
            city = self.rng.choices(cities, weights=weights, k=1)[0]
            # Signups ramp up over time, so early months are thinner.
            u = self.rng.random() ** 1.35
            created_at = cfg.start + timedelta(seconds=u * span)
            rows.append(
                {
                    "id": rider_id,
                    "name": person_name(self.rng),
                    "email": f"rider{rider_id}@ridewave.example",
                    "phone": f"+1415{rider_id:07d}",
                    "created_at": created_at,
                    "updated_at": created_at,
                }
            )
            rider = RiderSim(id=rider_id, city=city, created_at=created_at)
            self.riders.append(rider)
            self.riders_by_city[city].append(rider)
        db.insert_many(self.session, Rider.__table__, rows)
        self._signup_queue = sorted((r.created_at, r.city, r.id) for r in self.riders)
        self.session.commit()

    def _seed_drivers(self) -> None:
        cfg = self.config
        weights = city_weights()
        cities = list(weights)
        weights = [weights[c] for c in cities]

        driver_ids = db.allocate_ids(self.session, "drivers", cfg.drivers)
        vehicle_ids = db.allocate_ids(self.session, "vehicles", cfg.drivers)

        # Drivers sign up during the first 80% of the window.
        driver_rows: list[dict] = []
        vehicle_rows: list[dict] = []
        assignment_rows: list[dict] = []
        location_rows: list[dict] = []
        span = (cfg.end - cfg.start).total_seconds() * 0.8

        for index, (driver_id, vehicle_id) in enumerate(zip(driver_ids, vehicle_ids, strict=True)):
            city_name = self.rng.choices(cities, weights=weights, k=1)[0]
            created_at = cfg.start + timedelta(seconds=self.rng.random() * span)

            make, model = pick_vehicle(self.rng)
            plate = self._new_plate()
            driver_rows.append(
                {
                    "id": driver_id,
                    "name": person_name(self.rng),
                    "license_number": f"LIC-{driver_id:07d}",
                    "status": DriverStatus.OFFLINE.value,
                    "created_at": created_at,
                    "updated_at": created_at,
                }
            )
            vehicle_rows.append(
                {
                    "id": vehicle_id,
                    "make": make,
                    "model": model,
                    "year": vehicle_year(self.rng),
                    "color": self.rng.choice(
                        ("White", "Black", "Silver", "Gray", "Blue", "Red", "Green", "Beige")
                    ),
                    "license_plate": plate,
                    "created_at": created_at,
                    "updated_at": created_at,
                }
            )
            assignment_rows.append(
                {
                    "driver_id": driver_id,
                    "vehicle_id": vehicle_id,
                    "assigned_from": created_at,
                    "assigned_to": None,
                    "updated_at": created_at,
                }
            )

            anchor = CITIES[city_name]
            location_rows.append(
                {
                    "driver_id": driver_id,
                    "location_id": None,
                    "city": city_name,
                    "latitude": round(anchor.latitude + self.rng.uniform(-0.03, 0.03), 6),
                    "longitude": round(anchor.longitude + self.rng.uniform(-0.03, 0.03), 6),
                    "updated_at": created_at,
                }
            )

            # Full-time (5 days) vs part-time (3 days) driver.
            full_time = self.rng.random() < 0.7
            workdays = frozenset(
                self.rng.sample(range(7), k=5 if full_time else 3)
            )
            # ~18% of the fleet works the night shift, which keeps the 2-6am
            # market from collapsing to zero supply.
            if self.rng.random() < 0.18:
                shift_start_hour = self.rng.choice([19, 20, 21, 22, 23])
                shift_hours = round(self.rng.uniform(6, 9), 1)
            else:
                shift_start_hour = self.rng.choices(
                    population=[6, 7, 8, 9, 10, 12, 16, 17, 18],
                    weights=[6, 14, 16, 12, 8, 5, 7, 10, 8],
                    k=1,
                )[0]
                shift_hours = round(self.rng.uniform(5, 12), 1)

            self.drivers.append(
                DriverSim(
                    index=index,
                    id=driver_id,
                    city=city_name,
                    created_at=created_at,
                    quality=min(0.99, max(0.4, self.rng.gauss(0.86, 0.08))),
                    make=make,
                    model=model,
                    vehicle_id=vehicle_id,
                    shift_start_hour=shift_start_hour,
                    shift_hours=shift_hours,
                    workdays=workdays,
                    next_swap_at=created_at + timedelta(days=self.rng.randint(20, 150)),
                    vehicle_assigned_from=created_at,
                )
            )
            self.drivers_by_city[city_name].append(self.drivers[-1])

        db.insert_many(self.session, Driver.__table__, driver_rows)
        db.insert_many(self.session, Vehicle.__table__, vehicle_rows)
        db.insert_many(self.session, DriverVehicle.__table__, assignment_rows)
        db.insert_many(self.session, DriverLocationLatest.__table__, location_rows)
        self.session.commit()

        # Seed the vehicle-swap schedule once. Every later swap reschedules
        # itself, so this is the only other place that queues a swap event
        # (a second source would double-book the swap at the same instant).
        for driver in self.drivers:
            heapq.heappush(
                self._events,
                (driver.next_swap_at, 2, driver.index, driver.next_swap_at),
            )

    def _new_plate(self) -> str:
        while True:
            plate = license_plate(self.rng)
            if plate not in self._used_plates:
                self._used_plates.add(plate)
                return plate

    # ------------------------------------------------------------------
    # Time
    # ------------------------------------------------------------------
    def _check_day_rollover(self, now: datetime) -> None:
        for city_name in CITIES:
            local_day = local_time(now, city_name).date()
            if self._last_local_date.get(city_name) == local_day:
                continue
            self._last_local_date[city_name] = local_day
            self._drift_quality(city_name)
            self._plan_shifts(city_name, local_day, now)

    def _drift_quality(self, city_name: str) -> None:
        for driver in self.drivers_by_city[city_name]:
            driver.quality = min(0.99, max(0.35, driver.quality + self.rng.gauss(0, 0.012)))

    def _plan_shifts(self, city_name: str, local_day: date, now: datetime) -> None:
        offset = CITY_UTC_OFFSET[city_name]
        midnight_utc = datetime.combine(local_day, time(0, 0), tzinfo=UTC) - timedelta(hours=offset)
        weekday = local_day.weekday()

        for driver in self.drivers_by_city[city_name]:
            if driver.created_at > now:
                continue
            if weekday in driver.workdays:
                start = midnight_utc + timedelta(hours=driver.shift_start_hour)
                end = start + timedelta(hours=driver.shift_hours)
                if end > now:
                    heapq.heappush(
                        self._events, (max(start, now), 1, driver.index, end)
                    )
                    heapq.heappush(self._events, (end, 0, driver.index, end))



    def _process_events(self, until: datetime) -> None:
        while self._events and self._events[0][0] <= until:
            ts, kind, index, extra = heapq.heappop(self._events)
            driver = self.drivers[index]

            if kind == 1:  # shift starts
                if driver.status == DriverStatus.OFFLINE.value and driver.created_at <= ts:
                    driver.status = DriverStatus.AVAILABLE.value
                    driver.shift_end = extra
                    driver.pending_offline = False
                    self.available[driver.city].add(index)
            elif kind == 0:  # shift ends
                driver.shift_end = ts
                if driver.status == DriverStatus.AVAILABLE.value:
                    driver.status = DriverStatus.OFFLINE.value
                    self.available[driver.city].discard(index)
                elif driver.status == DriverStatus.ON_TRIP.value:
                    driver.pending_offline = True
            elif kind == 2:  # vehicle swap
                self._swap_vehicle(driver, ts)

    # ------------------------------------------------------------------
    # Demand
    # ------------------------------------------------------------------
    def _advance_signups(self, now: datetime) -> None:
        while (
            self._signup_pointer < len(self._signup_queue)
            and self._signup_queue[self._signup_pointer][0] <= now
        ):
            _, city, _ = self._signup_queue[self._signup_pointer]
            self._active_riders[city] += 1
            self._signup_pointer += 1

    def _surge_for(self, city: str, now: datetime) -> Decimal:
        key = (city, int(now.timestamp() // 600))
        cached = self._surge_cache.get(key)
        if cached is not None:
            return cached
        window = now - timedelta(minutes=10)
        recent = [ts for ts in self._request_window[city][-400:] if ts >= window]
        free = sum(1 for index in self.available[city] if self.drivers[index].busy_until <= now)
        multiplier = compute_multiplier(len(recent), free)
        self._surge_cache[key] = multiplier
        return multiplier

    def _generate_requests(self, now: datetime) -> None:
        bucket_hours = self.config.bucket_minutes / 60.0
        for city in CITIES:
            active = self._active_riders[city]
            if active == 0:
                continue
            lam = expected_requests(
                seed=self.config.seed,
                when_utc=now,
                city_name=city,
                active_riders=active,
                requests_per_1000_riders_hour=self.config.requests_per_1000_riders_hour,
                bucket_hours=bucket_hours,
            )
            for _ in range(poisson(self.rng, lam)):
                self._create_request(now, city)

    def _pick_rider(self, city: str, now: datetime) -> RiderSim | None:
        pool = self.riders_by_city[city]
        if not pool:
            return None
        for _ in range(6):
            rider = self.rng.choice(pool)
            if rider.created_at <= now and rider.busy_until <= now:
                return rider
        return None

    def _pick_driver(self, city: str, now: datetime) -> tuple[DriverSim | None, str]:
        """Return a driver plus a dispatch outcome used for the metrics."""
        indices = self.available[city]
        if not indices:
            return None, "no_supply"
        candidates = tuple(indices)
        # Drivers decline ~15% of requests; a ride is offered to at most four.
        for driver_index in self.rng.sample(candidates, k=min(4, len(candidates))):
            driver = self.drivers[driver_index]
            if driver.busy_until > now:
                continue
            if self.rng.random() < 0.85:
                return driver, "matched"

        # Sampling can keep hitting drivers who are finishing a trip; fall back
        # to a scan so a genuinely free driver is never reported as unavailable.
        for driver_index in candidates:
            driver = self.drivers[driver_index]
            if driver.busy_until <= now:
                return driver, "matched_after_scan"
        return None, "declined_or_busy"

    # ------------------------------------------------------------------
    # Rides
    # ------------------------------------------------------------------
    def _create_request(self, now: datetime, city: str) -> None:
        rider = self._pick_rider(city, now)
        if rider is None:
            self.metrics.incr("requests_skipped")
            return

        pool = self.locations_by_city[city]
        pickup = self.rng.choice(pool)
        dropoff = self.rng.choice(pool)
        if pickup["id"] == dropoff["id"]:
            dropoff = self.rng.choice(pool)

        distance = road_distance_miles(
            pickup["latitude"], pickup["longitude"], dropoff["latitude"], dropoff["longitude"]
        )
        surge = self._surge_for(city, now)
        self._request_window[city].append(now)
        if len(self._request_window[city]) > 600:
            self._request_window[city] = self._request_window[city][-300:]

        # Requests inside a bucket arrive at random seconds, not all on the
        # bucket boundary — otherwise every timestamp in the warehouse is a
        # suspicious :00/:10/:20.
        requested_at = now + timedelta(
            seconds=self.rng.uniform(0, max(1.0, self.config.bucket_minutes * 60 - 1))
        )

        self.metrics.incr("rides_requested")
        demand = demand_multiplier(self.config.seed, now, city)

        # Riders abandon more often when it is busy.
        abandon_probability = min(0.30, 0.04 + 0.05 * demand)
        if self.rng.random() < abandon_probability:
            cancel_at = requested_at + timedelta(minutes=self.rng.uniform(0.4, 4.0))
            rider.busy_until = cancel_at
            self._record_cancelled(
                rider,
                pickup["id"],
                dropoff["id"],
                distance,
                requested_at,
                cancel_at,
                CancelledBy.RIDER,
                self.rng.choice(("changed_mind", "wait_too_long", "found_other_ride")),
            )
            return

        driver, dispatch = self._pick_driver(city, now)
        self.metrics.incr(f"dispatch_{dispatch}")
        if driver is None:
            cancel_at = requested_at + timedelta(minutes=self.rng.uniform(3.0, 9.0))
            rider.busy_until = cancel_at
            self.metrics.incr("rides_no_driver")
            self._record_cancelled(
                rider,
                pickup["id"],
                dropoff["id"],
                distance,
                requested_at,
                cancel_at,
                CancelledBy.SYSTEM,
                "no_driver_available",
            )
            return

        # The API refuses an acceptance older than the configured timeout, so a
        # real client would have seen the ride expire instead.
        timeout_minutes = settings.ride_accept_timeout_seconds / 60.0
        accept_wait = min(
            timeout_minutes, min(8.0, max(0.3, self.rng.expovariate(1 / 1.6)))
        )
        accepted_at = requested_at + timedelta(minutes=accept_wait)
        driver.status = DriverStatus.ON_TRIP.value
        self.available[city].discard(driver.index)

        # Driver cancels after accepting (no-show).
        if self.rng.random() < 0.02:
            cancel_at = accepted_at + timedelta(minutes=self.rng.uniform(0.5, 4.0))
            driver.busy_until = cancel_at
            rider.busy_until = cancel_at
            self._release_driver(driver, cancel_at)
            self.metrics.incr("rides_driver_cancelled")
            self._record_cancelled(
                rider,
                pickup["id"],
                dropoff["id"],
                distance,
                requested_at,
                cancel_at,
                CancelledBy.DRIVER,
                "driver_cancelled",
                driver=driver,
                accepted_at=accepted_at,
            )
            return

        arrival = self.rng.uniform(2.0, 7.0)
        start_time = accepted_at + timedelta(minutes=arrival)
        duration = estimate_duration_minutes(distance, city, start_time) * self.rng.uniform(0.9, 1.15)
        end_time = start_time + timedelta(minutes=duration)

        driver.busy_until = end_time + timedelta(minutes=self.rng.uniform(0, 8))
        rider.busy_until = end_time + timedelta(minutes=self.rng.uniform(2, 10))

        self._record_completed(
            rider=rider,
            driver=driver,
            pickup_id=pickup["id"],
            dropoff_id=dropoff["id"],
            requested_at=requested_at,
            accepted_at=accepted_at,
            start_time=start_time,
            end_time=end_time,
            distance=distance,
            duration=duration,
            surge=surge,
            city=city,
        )
        self._release_driver(driver, end_time)

    def _release_driver(self, driver: DriverSim, at: datetime) -> None:
        if driver.status != DriverStatus.ON_TRIP.value:
            return
        if driver.pending_offline or at >= driver.shift_end:
            driver.status = DriverStatus.OFFLINE.value
            driver.pending_offline = False
            self.available[driver.city].discard(driver.index)
        else:
            driver.status = DriverStatus.AVAILABLE.value
            self.available[driver.city].add(driver.index)

    def _history(
        self, *steps: tuple[RideStatus, datetime]
    ) -> list[tuple[str, datetime]]:
        """Build a status history, rejecting any step the API would refuse."""
        history: list[tuple[str, datetime]] = []
        previous: RideStatus | None = None
        for status, at in steps:
            if previous is not None:
                ensure_transition(previous, status)
            history.append((status.value, at))
            previous = status
        return history

    def _record_cancelled(
        self,
        rider: RiderSim,
        pickup_id: int,
        dropoff_id: int,
        distance: float,
        requested_at: datetime,
        cancelled_at: datetime,
        cancelled_by: CancelledBy,
        reason: str,
        *,
        driver: DriverSim | None = None,
        accepted_at: datetime | None = None,
    ) -> None:
        steps: list[tuple[RideStatus, datetime]] = [(RideStatus.REQUESTED, requested_at)]
        if accepted_at is not None:
            steps.append((RideStatus.ACCEPTED, accepted_at))
        steps.append((RideStatus.CANCELLED, cancelled_at))
        record = RideRecord(
            rider_id=rider.id,
            driver_id=driver.id if driver else None,
            vehicle_id=driver.vehicle_id if driver else None,
            pickup_location_id=pickup_id,
            dropoff_location_id=dropoff_id,
            requested_at=requested_at,
            status=RideStatus.CANCELLED.value,
            accepted_at=accepted_at,
            distance_miles=Decimal(str(round(distance, 2))),
            cancel_reason=reason,
            cancelled_by=cancelled_by.value,
            history=self._history(*steps),
        )
        self._pending.append(record)
        self.metrics.incr("rides_cancelled")

    def _record_completed(
        self,
        *,
        rider: RiderSim,
        driver: DriverSim,
        pickup_id: int,
        dropoff_id: int,
        requested_at: datetime,
        accepted_at: datetime,
        start_time: datetime,
        end_time: datetime,
        distance: float,
        duration: float,
        surge: Decimal,
        city: str,
    ) -> None:
        quote = quote_fare(
            make=driver.make,
            model=driver.model,
            city_name=city,
            distance_miles=round(distance, 2),
            duration_minutes=max(0.5, duration),
            surge_multiplier=surge,
        )
        record = RideRecord(
            rider_id=rider.id,
            driver_id=driver.id,
            vehicle_id=driver.vehicle_id,
            pickup_location_id=pickup_id,
            dropoff_location_id=dropoff_id,
            requested_at=requested_at,
            status=RideStatus.COMPLETED.value,
            accepted_at=accepted_at,
            start_time=start_time,
            end_time=end_time,
            distance_miles=Decimal(str(round(distance, 2))),
            fare={
                "base_fare": quote.base_fare,
                "distance_fare": quote.distance_fare,
                "time_fare": quote.time_fare,
                "surge_multiplier": quote.surge_multiplier,
                "total_fare": quote.total_fare,
            },
            history=self._history(
                (RideStatus.REQUESTED, requested_at),
                (RideStatus.ACCEPTED, accepted_at),
                (RideStatus.IN_PROGRESS, start_time),
                (RideStatus.COMPLETED, end_time),
            ),
        )
        self.metrics.incr("rides_completed")
        self._add_payments(record, quote.total_fare, end_time)
        self._add_rating(record, driver, end_time)
        self._pending.append(record)

    def _add_payments(self, record: RideRecord, fare: Decimal, end_time: datetime) -> None:
        method = self.rng.choices(
            [m for m, _ in PAYMENT_MIX], weights=[w for _, w in PAYMENT_MIX], k=1
        )[0]
        # Card payers tip more often and more generously than cash payers.
        tip_probability, tip_low, tip_high = {
            PaymentMethod.CARD: (0.75, 0.05, 0.25),
            PaymentMethod.WALLET: (0.60, 0.03, 0.18),
            PaymentMethod.CASH: (0.45, 0.02, 0.12),
        }[method]
        tip = Decimal("0.00")
        if self.rng.random() < tip_probability:
            rate = self.rng.uniform(tip_low, tip_high)
            tip = (fare * Decimal(str(round(rate, 4)))).quantize(Decimal("0.01"))

        paid_at = end_time + timedelta(minutes=self.rng.uniform(0, 45))
        attempt = 0
        failure_reason = authorise(method, self.rng)
        failed = failure_reason is not None

        record.payments.append(
            {
                "amount": fare,
                "tip_amount": tip if not failed else Decimal("0.00"),
                "payment_method": method.value,
                "payment_status": PaymentStatus.FAILED.value if failed else PaymentStatus.CAPTURED.value,
                "transaction_time": paid_at,
                "attempt": attempt,
                "failure_reason": failure_reason,
            }
        )
        if failed:
            self.metrics.incr("payments_failed")
            # 90% of failures are retried and succeed shortly afterwards.
            if self.rng.random() < settings.payment_retry_success_rate:
                retry_at = paid_at + timedelta(minutes=self.rng.uniform(2, 40))
                record.payments.append(
                    {
                        "amount": fare,
                        "tip_amount": tip,
                        "payment_method": method.value,
                        "payment_status": PaymentStatus.CAPTURED.value,
                        "transaction_time": retry_at,
                        "attempt": 1,
                        "failure_reason": None,
                    }
                )
                self.metrics.incr("payments_retried")
        if record.payments[-1]["payment_status"] == PaymentStatus.CAPTURED.value:
            self.metrics.incr("payments_captured")
            # A small share of captured payments are refunded later.
            if self.rng.random() < 0.01:
                record.payments[-1]["refund"] = True
                record.payments[-1]["refund_at"] = record.payments[-1][
                    "transaction_time"
                ] + timedelta(hours=self.rng.uniform(2, 72))

    def _add_rating(self, record: RideRecord, driver: DriverSim, end_time: datetime) -> None:
        if self.rng.random() > 0.72:
            return
        raw = 1 + 4 * driver.quality + self.rng.gauss(0, 0.6)
        rating = max(1, min(5, int(round(raw))))

        if self.rng.random() < self.config.late_rating_probability:
            delay = timedelta(minutes=self.rng.uniform(60, 480))
        else:
            delay = timedelta(minutes=self.rng.uniform(0.2, 60))
        created_at = end_time + delay

        record.rating = {"rating_for_driver": rating, "created_at": created_at}
        self.metrics.incr("ratings")

    # ------------------------------------------------------------------
    # Vehicle swaps
    # ------------------------------------------------------------------
    def _swap_vehicle(self, driver: DriverSim, at: datetime) -> None:
        # Never close an assignment in the same instant it opened.
        at = max(at, driver.vehicle_assigned_from + timedelta(seconds=1))
        db.set_clock(self.session, at)
        make, model = pick_vehicle(self.rng)
        vehicle_id = db.allocate_ids(self.session, "vehicles", 1)[0]
        self.session.execute(
            Vehicle.__table__.insert(),
            {
                "id": vehicle_id,
                "make": make,
                "model": model,
                "year": vehicle_year(self.rng),
                "color": self.rng.choice(
                    ("White", "Black", "Silver", "Gray", "Blue", "Red", "Green", "Beige")
                ),
                "license_plate": self._new_plate(),
                "created_at": at,
                "updated_at": at,
            },
        )
        self.session.execute(
            update(DriverVehicle)
            .where(
                DriverVehicle.driver_id == driver.id,
                DriverVehicle.assigned_to.is_(None),
            )
            .values(assigned_to=at)
        )
        self.session.execute(
            DriverVehicle.__table__.insert(),
            {
                "driver_id": driver.id,
                "vehicle_id": vehicle_id,
                "assigned_from": at,
                "assigned_to": None,
                "updated_at": at,
            },
        )
        driver.vehicle_id = vehicle_id
        driver.make = make
        driver.model = model
        driver.vehicle_assigned_from = at
        mean_days = 1.0 / max(1e-6, self.config.vehicle_swap_probability_per_month / 30.0)
        driver.next_swap_at = at + timedelta(
            days=max(14, int(self.rng.expovariate(1.0 / mean_days)))
        )
        self.metrics.incr("vehicle_swaps")
        heapq.heappush(self._events, (driver.next_swap_at, 2, driver.index, driver.next_swap_at))

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    def flush(self) -> None:
        started = __import__("time").perf_counter()
        try:
            self._flush()
        finally:
            self._flush_seconds += __import__("time").perf_counter() - started

    def _flush(self) -> None:
        if not self._pending:
            self.session.commit()
            return

        batch, self._pending = self._pending, []
        ride_ids = db.allocate_ids(self.session, "rides", len(batch))

        history_count = sum(len(r.history) for r in batch)
        fare_count = sum(1 for r in batch if r.fare)
        payment_count = sum(len(r.payments) for r in batch)
        rating_count = sum(1 for r in batch if r.rating)

        history_ids = iter(db.allocate_ids(self.session, "ride_status_history", history_count))
        fare_ids = iter(db.allocate_ids(self.session, "fares", fare_count))
        payment_ids = iter(db.allocate_ids(self.session, "payments", payment_count))
        rating_ids = iter(db.allocate_ids(self.session, "ride_ratings", rating_count))

        ride_rows: list[dict] = []
        history_rows: list[dict] = []
        fare_rows: list[dict] = []
        payment_rows: list[dict] = []
        rating_rows: list[dict] = []
        refunded_payments: list[tuple[int, datetime]] = []

        for record, ride_id in zip(batch, ride_ids, strict=True):
            ride_rows.append(
                {
                    "id": ride_id,
                    "rider_id": record.rider_id,
                    "driver_id": record.driver_id,
                    "vehicle_id": record.vehicle_id,
                    "pickup_location_id": record.pickup_location_id,
                    "dropoff_location_id": record.dropoff_location_id,
                    "requested_at": record.requested_at,
                    "accepted_at": record.accepted_at,
                    "start_time": record.start_time,
                    "end_time": record.end_time,
                    "status": record.status,
                    "distance_miles": record.distance_miles,
                    "cancel_reason": record.cancel_reason,
                    "cancelled_by": record.cancelled_by,
                    "updated_at": record.history[-1][1],
                }
            )
            for status, changed_at in record.history:
                history_rows.append(
                    {
                        "id": next(history_ids),
                        "ride_id": ride_id,
                        "status": status,
                        "changed_at": changed_at,
                    }
                )
            if record.fare:
                fare_rows.append(
                    {
                        "id": next(fare_ids),
                        "ride_id": ride_id,
                        "base_fare": record.fare["base_fare"],
                        "distance_fare": record.fare["distance_fare"],
                        "time_fare": record.fare["time_fare"],
                        "surge_multiplier": record.fare["surge_multiplier"],
                        "total_fare": record.fare["total_fare"],
                        "computed_at": record.end_time,
                        "updated_at": record.end_time,
                    }
                )
            for payment in record.payments:
                payment_id = next(payment_ids)
                payment_rows.append(
                    {
                        "id": payment_id,
                        "ride_id": ride_id,
                        "amount": payment["amount"],
                        "tip_amount": payment["tip_amount"],
                        "payment_method": payment["payment_method"],
                        "payment_status": payment["payment_status"],
                        "transaction_time": payment["transaction_time"],
                        "idempotency_key": f"sim-{ride_id}-{payment['attempt']}",
                        "failure_reason": payment["failure_reason"],
                        "updated_at": payment["transaction_time"],
                    }
                )
                if payment.get("refund"):
                    refunded_payments.append((payment_id, payment["refund_at"]))
            if record.rating:
                rating_rows.append(
                    {
                        "id": next(rating_ids),
                        "ride_id": ride_id,
                        "rider_id": record.rider_id,
                        "driver_id": record.driver_id,
                        "rating_for_driver": record.rating["rating_for_driver"],
                        "created_at": record.rating["created_at"],
                    }
                )

        db.insert_many(self.session, Ride.__table__, ride_rows)
        db.insert_many(self.session, RideStatusHistory.__table__, history_rows)
        db.insert_many(self.session, Fare.__table__, fare_rows)
        db.insert_many(self.session, Payment.__table__, payment_rows)
        db.insert_many(self.session, RideRating.__table__, rating_rows)

        if refunded_payments:
            # One historical clock per refund instant, so the trigger records the
            # moment the refund happened rather than the moment we wrote the row.
            by_instant: dict[datetime, list[int]] = {}
            for payment_id, refund_at in refunded_payments:
                by_instant.setdefault(refund_at, []).append(payment_id)
            for refund_at, ids in by_instant.items():
                db.set_clock(self.session, refund_at)
                self.session.execute(
                    text("UPDATE payments SET payment_status = 'refunded' WHERE id = ANY(:ids)"),
                    {"ids": ids},
                )
            self.metrics.incr("payments_refunded", len(refunded_payments))

        self.session.commit()

    def _persist_driver_status(self) -> None:
        # The snapshot is written at the end of the simulated window, so that is
        # the honest change time for the final status of every driver.
        db.set_clock(self.session, self.config.end)
        rows = [
            {"id": d.id, "status": d.status if d.status != DriverStatus.ON_TRIP.value else "offline"}
            for d in self.drivers
        ]
        if rows:
            self.session.execute(
                text("UPDATE drivers SET status = :status WHERE id = :id"), rows
            )
        self.session.commit()

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    def run(self) -> dict[str, object]:
        cfg = self.config
        if db.is_seeded(self.session):
            raise RuntimeError(
                "database already contains riders; truncate first (make reset) "
                "so the seeded signup timeline matches the backfill window"
            )
        self.seed_static()

        now = cfg.start
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        while now < cfg.end:
            self._advance_signups(now)
            self._check_day_rollover(now)
            self._process_events(now)
            self._generate_requests(now)
            self.metrics.sim_now = now.isoformat()

            if len(self._pending) >= 20000:
                self.flush()

            if self._last_day_log != now.date():
                self._last_day_log = now.date()
                self._report(cfg, now)

            now += cfg.bucket

        self.flush()
        self._persist_driver_status()
        self.session.commit()

        # Anything still scheduled (e.g. the last working day) is irrelevant for
        # historical data; we stop at the end of the window.
        rows = int(self.session.execute(text("SELECT count(*) FROM rides")).scalar() or 0)
        summary = self.metrics.snapshot()
        summary["rides_in_database"] = rows
        summary["write_seconds"] = round(self._flush_seconds, 1)
        return summary

    def _report(self, cfg: SimConfig, now: datetime) -> None:
        if not cfg.verbose:
            return
        pct = 100 * (now - cfg.start).total_seconds() / max(
            1.0, (cfg.end - cfg.start).total_seconds()
        )
        snapshot = self.metrics.snapshot()
        online = sum(len(v) for v in self.available.values())
        print(
            f"[sim] {now.date().isoformat()} {int(pct):3d}% | "
            f"requested={snapshot['rides_requested']:>8} "
            f"completed={snapshot['rides_completed']:>8} "
            f"cancelled={snapshot['rides_cancelled']:>7} "
            f"cancel_rate={snapshot['cancel_rate']:.3f} "
            f"online_drivers={online}",
            flush=True,
        )
        if now.day % 5 == 1:
            supply = " ".join(
                f"{name[:3]}={len(self.available[name])}"
                for name in CITIES
            )
            print(f"        supply: {supply}", flush=True)

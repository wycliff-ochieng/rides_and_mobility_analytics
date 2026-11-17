"""Demand model.

Ride requests follow a time-of-day curve with commuting peaks, weekday/weekend
differences, Friday/Saturday night peaks, mild seasonality and per-city weights.
Day-to-day noise is derived deterministically from the simulator seed so runs
stay reproducible.
"""

from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta
from functools import lru_cache

from app.cities import CITIES, CITY_UTC_OFFSET

#: Multiplier by local hour (0-23).
HOUR_CURVE: tuple[float, ...] = (
    0.45, 0.32, 0.24, 0.18, 0.16, 0.24, 0.45, 0.85,
    1.15, 1.05, 0.85, 0.80, 0.90, 0.86, 0.82, 0.92,
    1.10, 1.35, 1.45, 1.20, 1.00, 0.96, 0.90, 0.68,
)

#: Monday .. Sunday.
WEEKDAY_FACTOR: tuple[float, ...] = (0.95, 0.92, 0.95, 1.00, 1.25, 1.30, 0.85)

#: Friday/Saturday night uplift applied to the small hours as well.
NIGHT_UPLIFT = 1.7


def local_time(when_utc: datetime, city_name: str) -> datetime:
    """Convert a UTC instant to the city's rough local wall-clock time."""
    return when_utc + timedelta(hours=CITY_UTC_OFFSET.get(city_name, -5))


def is_night_out(local_dt: datetime) -> bool:
    """Friday and Saturday nights, including the small hours of the next day."""
    dow = local_dt.weekday()  # Monday == 0
    hour = local_dt.hour
    return (dow == 4 and hour >= 22) or (dow == 5 and hour < 3) or (
        dow == 5 and hour >= 22
    ) or (dow == 6 and hour < 3)


def seasonal_factor(local_dt: datetime) -> float:
    """Mild yearly seasonality: busier in late spring and around the holidays."""
    return _seasonal_for_day(local_dt.date())


@lru_cache(maxsize=4096)
def _seasonal_for_day(day: date) -> float:
    day_of_year = day.timetuple().tm_yday
    base = 1.0 + 0.10 * math.sin(2 * math.pi * (day_of_year - 80) / 365.0)
    if day.month == 12 and day.day >= 18:
        base *= 1.08
    return base


def day_noise(seed: int, local_dt: datetime, city_name: str) -> float:
    """Deterministic per-day, per-city noise (weather, events, outages)."""
    return _day_noise(seed, city_name, local_dt.date().isoformat())


@lru_cache(maxsize=16384)
def _day_noise(seed: int, city_name: str, day_iso: str) -> float:
    rng = random.Random(f"{seed}:{city_name}:{day_iso}")
    return rng.uniform(0.82, 1.12)


@lru_cache(maxsize=32768)
def _day_multiplier(seed: int, city_name: str, day_iso: str) -> float:
    """Everything that only changes at midnight local time."""
    day = date.fromisoformat(day_iso)
    return _seasonal_for_day(day) * _day_noise(seed, city_name, day_iso)


def demand_multiplier(seed: int, when_utc: datetime, city_name: str) -> float:
    local_dt = local_time(when_utc, city_name)
    factor = HOUR_CURVE[local_dt.hour] * WEEKDAY_FACTOR[local_dt.weekday()]
    if is_night_out(local_dt):
        factor *= NIGHT_UPLIFT
    factor *= _day_multiplier(seed, city_name, local_dt.date().isoformat())
    return factor


def city_weights() -> dict[str, float]:
    total = sum(city.demand_weight for city in CITIES.values())
    return {name: city.demand_weight / total for name, city in CITIES.items()}


def expected_requests(
    *,
    seed: int,
    when_utc: datetime,
    city_name: str,
    active_riders: int,
    requests_per_1000_riders_hour: float,
    bucket_hours: float,
) -> float:
    base = (active_riders / 1000.0) * requests_per_1000_riders_hour * bucket_hours
    return max(0.0, base * demand_multiplier(seed, when_utc, city_name))


def poisson(rng: random.Random, lam: float) -> int:
    """Poisson sample (Knuth for small lambdas, normal approximation above)."""
    if lam <= 0:
        return 0
    if lam > 40:
        return max(0, int(round(rng.gauss(lam, math.sqrt(lam)))))
    limit = math.exp(-lam)
    count = 0
    product = rng.random()
    while product > limit:
        count += 1
        product *= rng.random()
    return count

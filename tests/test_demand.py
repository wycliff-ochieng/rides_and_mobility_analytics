"""Unit tests for the demand model's shape."""

from __future__ import annotations

import random
from datetime import datetime, timezone

from simulator.demand import demand_multiplier, expected_requests, local_time, poisson

SEED = 1234


def test_morning_peak_beats_the_small_hours() -> None:
    # 13:00 UTC is 08:00 in New York.
    morning = datetime(2026, 3, 2, 13, 0, tzinfo=timezone.utc)
    night = datetime(2026, 3, 2, 8, 0, tzinfo=timezone.utc)  # 03:00 local
    assert demand_multiplier(SEED, morning, "New York") > demand_multiplier(SEED, night, "New York")


def test_friday_night_is_busier_than_a_weeknight() -> None:
    friday_late = datetime(2026, 3, 7, 5, 0, tzinfo=timezone.utc)  # Fri 00:00 New York
    wednesday_late = datetime(2026, 3, 5, 5, 0, tzinfo=timezone.utc)
    assert demand_multiplier(SEED, friday_late, "New York") > demand_multiplier(
        SEED, wednesday_late, "New York"
    )


def test_demand_is_scaled_by_active_riders() -> None:
    when = datetime(2026, 3, 2, 18, 0, tzinfo=timezone.utc)
    small = expected_requests(
        seed=SEED,
        when_utc=when,
        city_name="Chicago",
        active_riders=100,
        requests_per_1000_riders_hour=70,
        bucket_hours=1,
    )
    large = expected_requests(
        seed=SEED,
        when_utc=when,
        city_name="Chicago",
        active_riders=1000,
        requests_per_1000_riders_hour=70,
        bucket_hours=1,
    )
    assert large > small * 9


def test_each_city_has_its_own_local_clock() -> None:
    when = datetime(2026, 3, 2, 20, 0, tzinfo=timezone.utc)
    assert local_time(when, "New York").hour == 15
    assert local_time(when, "Los Angeles").hour == 12


def test_poisson_has_the_expected_mean() -> None:
    rng = random.Random(42)
    samples = [poisson(rng, 8.0) for _ in range(4000)]
    mean = sum(samples) / len(samples)
    assert 7.3 < mean < 8.7
    assert poisson(rng, 0) == 0


def test_same_seed_gives_same_curve() -> None:
    when = datetime(2026, 7, 4, 22, 0, tzinfo=timezone.utc)
    assert demand_multiplier(1, when, "Miami") == demand_multiplier(1, when, "Miami")

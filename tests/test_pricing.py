from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from app.enums import VehicleTier
from app.pricing import (
    TIER_RATES,
    estimate_duration_minutes,
    haversine_miles,
    quote_fare,
    road_distance_miles,
    traffic_speed_mph,
    vehicle_tier,
)


def test_tier_derivation_from_make_and_model() -> None:
    assert vehicle_tier("Tesla", "Model 3") is VehicleTier.PREMIUM
    assert vehicle_tier("BMW", "5 Series") is VehicleTier.PREMIUM
    assert vehicle_tier("Toyota", "Camry") is VehicleTier.COMFORT
    assert vehicle_tier("Honda", "Civic") is VehicleTier.ECONOMY


def test_premium_costs_more_than_economy_for_the_same_trip() -> None:
    economic = quote_fare(
        make="Toyota",
        model="Corolla",
        city_name="Chicago",
        distance_miles=6.0,
        duration_minutes=18.0,
    )
    premium = quote_fare(
        make="Tesla",
        model="Model Y",
        city_name="Chicago",
        distance_miles=6.0,
        duration_minutes=18.0,
    )
    assert premium.total_fare > economic.total_fare
    assert premium.tier is VehicleTier.PREMIUM
    assert economic.tier is VehicleTier.ECONOMY


def test_surge_scales_the_total_but_not_the_components() -> None:
    base = quote_fare(
        make="Toyota", model="Corolla", city_name="Miami", distance_miles=5, duration_minutes=15
    )
    surged = quote_fare(
        make="Toyota",
        model="Corolla",
        city_name="Miami",
        distance_miles=5,
        duration_minutes=15,
        surge_multiplier=Decimal("2.00"),
    )
    assert surged.base_fare == base.base_fare
    assert surged.total_fare == (base.total_fare * 2).quantize(Decimal("0.01"))


def test_minimum_fare_is_enforced() -> None:
    quote = quote_fare(
        make="Toyota", model="Corolla", city_name="Phoenix", distance_miles=0.2, duration_minutes=1
    )
    # Phoenix fare multiplier is 0.92, so the floor is 5.00 * 0.92.
    assert quote.total_fare == (TIER_RATES[VehicleTier.ECONOMY].min_fare * Decimal("0.92")).quantize(
        Decimal("0.01")
    )


def test_surge_is_clamped_to_the_allowed_range() -> None:
    quote = quote_fare(
        make="Toyota",
        model="Corolla",
        city_name="Seattle",
        distance_miles=3,
        duration_minutes=10,
        surge_multiplier=99,
    )
    assert quote.surge_multiplier == Decimal("10.00")


def test_city_multiplier_applies() -> None:
    nyc = quote_fare(
        make="Toyota", model="Corolla", city_name="New York", distance_miles=5, duration_minutes=15
    )
    phoenix = quote_fare(
        make="Toyota", model="Corolla", city_name="Phoenix", distance_miles=5, duration_minutes=15
    )
    assert nyc.total_fare > phoenix.total_fare


def test_distance_and_duration_helpers() -> None:
    # ~1 degree of latitude is ~69 miles.
    assert 68 < haversine_miles(40.0, -74.0, 41.0, -74.0) < 70
    assert road_distance_miles(40.0, -74.0, 41.0, -74.0) > haversine_miles(40.0, -74.0, 41.0, -74.0)

    rush_hour = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)  # Monday 08:00
    night = datetime(2026, 6, 1, 3, 0, tzinfo=timezone.utc)
    assert traffic_speed_mph("New York", rush_hour) < traffic_speed_mph("New York", night)
    assert estimate_duration_minutes(10, "New York", rush_hour) > estimate_duration_minutes(
        10, "New York", night
    )

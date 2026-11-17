"""Fare model.

Everything here is a pure function of its inputs so the API, the tests and the
simulator can never disagree about what a ride costs.

Pricing shape (per tier, before city multiplier and surge):

    total = max(min_fare, (base + miles * per_mile + minutes * per_minute) * surge)

The vehicle tier is *derived* from make/model, never stored, so a changed pricing
table cannot silently rewrite historical fares (fares are persisted per ride).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from app.cities import CITIES, City
from app.enums import VehicleTier

TWO_PLACES = Decimal("0.01")


@dataclass(frozen=True)
class TierRates:
    base_fare: Decimal
    per_mile: Decimal
    per_minute: Decimal
    min_fare: Decimal


TIER_RATES: dict[VehicleTier, TierRates] = {
    VehicleTier.ECONOMY: TierRates(Decimal("2.50"), Decimal("1.20"), Decimal("0.25"), Decimal("5.00")),
    VehicleTier.COMFORT: TierRates(Decimal("3.50"), Decimal("1.75"), Decimal("0.35"), Decimal("7.00")),
    VehicleTier.PREMIUM: TierRates(Decimal("5.00"), Decimal("2.75"), Decimal("0.50"), Decimal("12.00")),
}

#: Make -> default tier.
MAKE_TIER: dict[str, VehicleTier] = {
    "Toyota": VehicleTier.ECONOMY,
    "Honda": VehicleTier.ECONOMY,
    "Hyundai": VehicleTier.ECONOMY,
    "Nissan": VehicleTier.ECONOMY,
    "Chevrolet": VehicleTier.ECONOMY,
    "Ford": VehicleTier.COMFORT,
    "Tesla": VehicleTier.PREMIUM,
    "BMW": VehicleTier.PREMIUM,
}

#: Model-level overrides (a Prius is not a Camry).
MODEL_TIER: dict[str, VehicleTier] = {
    "Camry": VehicleTier.COMFORT,
    "Accord": VehicleTier.COMFORT,
    "Explorer": VehicleTier.COMFORT,
    "Model 3": VehicleTier.PREMIUM,
    "Model Y": VehicleTier.PREMIUM,
    "3 Series": VehicleTier.PREMIUM,
    "5 Series": VehicleTier.PREMIUM,
}

TIER_ORDER = {VehicleTier.ECONOMY: 0, VehicleTier.COMFORT: 1, VehicleTier.PREMIUM: 2}


def vehicle_tier(make: str, model: str) -> VehicleTier:
    if model in MODEL_TIER:
        return MODEL_TIER[model]
    return MAKE_TIER.get(make, VehicleTier.ECONOMY)


def tier_rates(make: str, model: str) -> TierRates:
    return TIER_RATES[vehicle_tier(make, model)]


def haversine_miles(
    lat1: float | Decimal, lon1: float | Decimal, lat2: float | Decimal, lon2: float | Decimal
) -> float:
    """Great-circle distance in miles."""
    r = 3958.7613
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = p2 - p1
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def road_distance_miles(
    lat1: float | Decimal, lon1: float | Decimal, lat2: float | Decimal, lon2: float | Decimal
) -> float:
    """Street-network approximation: great-circle distance plus a detour factor."""
    crow = haversine_miles(lat1, lon1, lat2, lon2)
    return max(0.3, round(crow * 1.32 + 0.15, 2))


def city_of(city_name: str) -> City:
    return CITIES.get(city_name, CITIES["New York"])


def traffic_speed_mph(city_name: str, when: datetime) -> float:
    """Effective average speed, accounting for rush hour and late-night free flow."""
    city = city_of(city_name)
    hour = when.hour
    weekday = when.weekday() < 5
    factor = 1.0
    if weekday and (7 <= hour <= 9 or 16 <= hour <= 19):
        factor = 0.62
    elif weekday and (10 <= hour <= 15):
        factor = 0.85
    elif hour >= 23 or hour <= 4:
        factor = 1.20
    elif not weekday and 10 <= hour <= 18:
        factor = 0.92
    return max(5.0, city.base_speed_mph * factor)


def estimate_duration_minutes(distance_miles: float, city_name: str, when: datetime) -> float:
    speed = traffic_speed_mph(city_name, when)
    return max(2.0, (distance_miles / speed) * 60.0)


@dataclass(frozen=True)
class FareQuote:
    base_fare: Decimal
    distance_fare: Decimal
    time_fare: Decimal
    surge_multiplier: Decimal
    total_fare: Decimal
    tier: VehicleTier


def _money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def quote_fare(
    *,
    make: str,
    model: str,
    city_name: str,
    distance_miles: float,
    duration_minutes: float,
    surge_multiplier: Decimal | float = Decimal("1.0"),
) -> FareQuote:
    rates = tier_rates(make, model)
    city = city_of(city_name)
    multiplier = Decimal(str(city.fare_multiplier))

    surge = Decimal(str(surge_multiplier)).quantize(TWO_PLACES)
    surge = min(max(surge, Decimal("1.00")), Decimal("10.00"))

    base = rates.base_fare * multiplier
    distance = rates.per_mile * Decimal(str(round(distance_miles, 2))) * multiplier
    duration = rates.per_minute * Decimal(str(round(duration_minutes, 2))) * multiplier

    raw = (base + distance + duration) * surge
    total = max(raw, rates.min_fare * multiplier)

    return FareQuote(
        base_fare=_money(base),
        distance_fare=_money(distance),
        time_fare=_money(duration),
        surge_multiplier=surge,
        total_fare=_money(total),
        tier=vehicle_tier(make, model),
    )


def quote_default_fare(
    *,
    city_name: str,
    distance_miles: float,
    duration_minutes: float,
    surge_multiplier: Decimal | float = Decimal("1.0"),
) -> FareQuote:
    """Estimate used before a vehicle is known (economy is the fleet default)."""
    return quote_fare(
        make="Toyota",
        model="Corolla",
        city_name=city_name,
        distance_miles=distance_miles,
        duration_minutes=duration_minutes,
        surge_multiplier=surge_multiplier,
    )

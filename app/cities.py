"""Reference geography: the 8 markets RideWave operates in.

Shared by pricing (fare multipliers, traffic speeds) and the simulator (seeding
addresses and demand weights). Coordinates are city-centre anchors; individual
addresses are scattered around them.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class City:
    name: str
    state: str
    latitude: float
    longitude: float
    zip_codes: tuple[str, ...]
    #: Fare multiplier applied on top of the tier rates.
    fare_multiplier: float
    #: Relative share of total ride requests.
    demand_weight: float
    #: Free-flow average speed in mph.
    base_speed_mph: float
    #: Spread of addresses around the anchor, in degrees (~0.01 deg = 0.7 mi).
    radius_deg: float = 0.09


CITIES: dict[str, City] = {
    c.name: c
    for c in (
        City("New York", "NY", 40.7128, -74.0060, ("10001", "10003", "10011", "10014"), 1.25, 1.70, 12.5),
        City("Los Angeles", "CA", 34.0522, -118.2437, ("90012", "90015", "90025", "90046"), 1.15, 1.45, 18.0),
        City("Chicago", "IL", 41.8781, -87.6298, ("60601", "60605", "60611", "60614"), 1.05, 1.20, 16.0),
        City("Houston", "TX", 29.7604, -95.3698, ("77002", "77005", "77006", "77019"), 0.95, 1.00, 22.0),
        City("Phoenix", "AZ", 33.4484, -112.0740, ("85004", "85006", "85016", "85018"), 0.92, 0.80, 24.0),
        City("Philadelphia", "PA", 39.9526, -75.1652, ("19102", "19103", "19106", "19107"), 1.00, 0.90, 16.0),
        City("Seattle", "WA", 47.6062, -122.3321, ("98101", "98104", "98109", "98122"), 1.12, 0.90, 15.0),
        City("Miami", "FL", 25.7617, -80.1918, ("33101", "33127", "33139", "33130"), 1.08, 0.85, 17.0),
    )
}

CITY_NAMES = tuple(CITIES)

#: Approximate UTC offsets used by the simulator when reasoning about local time.
CITY_UTC_OFFSET: dict[str, int] = {
    "New York": -5,
    "Los Angeles": -8,
    "Chicago": -6,
    "Houston": -6,
    "Phoenix": -7,
    "Philadelphia": -5,
    "Seattle": -8,
    "Miami": -5,
}

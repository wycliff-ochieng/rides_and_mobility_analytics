"""Address generation for the location pool.

Rather than inventing a new address for every ride (hundreds of thousands of
rows), each city gets a pool of a few hundred real-ish addresses that rides
reuse — which is also how addresses behave in reality (people live in the same
buildings).
"""

from __future__ import annotations

import math
import random

from app.cities import City

STREET_NAMES = (
    "Main St", "Oak Ave", "Pine St", "Maple Dr", "Cedar Ln", "Elm St", "Washington Ave",
    "Lakeview Dr", "Park Blvd", "Broadway", "Market St", "2nd Ave", "3rd St", "5th Ave",
    "Sunset Blvd", "Riverside Dr", "Highland Rd", "Franklin St", "Jefferson Ave", "Lincoln St",
    "Church St", "Union Ave", "Spring St", "Walnut St", "Chestnut St", "Harbor Dr",
)


def _scatter(rng: random.Random, city: City) -> tuple[float, float]:
    """Gaussian scatter around the anchor, clipped to the city radius."""
    angle = rng.uniform(0, 2 * math.pi)
    radius = abs(rng.gauss(0, city.radius_deg / 2.2))
    radius = min(radius, city.radius_deg)
    dlat = radius * math.cos(angle)
    dlon = radius * math.sin(angle) / max(0.2, math.cos(math.radians(city.latitude)))
    return round(city.latitude + dlat, 6), round(city.longitude + dlon, 6)


def generate_addresses(city: City, count: int, rng: random.Random) -> list[dict]:
    seen: set[str] = set()
    addresses: list[dict] = []
    while len(addresses) < count:
        street = rng.choice(STREET_NAMES)
        number = rng.randint(1, 9800)
        unit = rng.choice(("", f" Apt {rng.randint(1, 40)}", f" Unit {rng.randint(1, 12)}"))
        line = f"{number} {street}{unit}"
        if line in seen:
            continue
        seen.add(line)
        latitude, longitude = _scatter(rng, city)
        addresses.append(
            {
                "address_line": line,
                "city": city.name,
                "state": city.state,
                "zip_code": rng.choice(city.zip_codes),
                "latitude": latitude,
                "longitude": longitude,
            }
        )
    return addresses

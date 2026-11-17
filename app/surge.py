"""Surge pricing from live demand/supply pressure.

A ride is surging when more riders are waiting in a city than there are
available drivers. The multiplier is cached for a few seconds per city so a
burst of requests does not stampede the database.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import DriverStatus, RideStatus
from app.models import Driver, DriverLocationLatest, Location, Ride

CACHE_TTL_SECONDS = 20.0
MAX_SURGE = Decimal("3.00")

#: (city, bucket) -> (expires_at, multiplier)
_cache: dict[str, tuple[float, Decimal]] = {}


def compute_multiplier(open_requests: int, available_drivers: int) -> Decimal:
    """Surge from the ratio of waiting riders to idle drivers.

    Below 0.2 waiting riders per idle driver the market is comfortable and the
    multiplier is 1.0. Above that it rises linearly and is capped at 3x, which
    is roughly how consumer ride-hailing behaves.
    """
    if available_drivers <= 0:
        return MAX_SURGE if open_requests > 0 else Decimal("1.00")
    ratio = open_requests / available_drivers
    if ratio < 0.2:
        return Decimal("1.00")
    multiplier = 1.0 + (ratio - 0.2) * 1.1
    return min(Decimal(str(round(multiplier, 2))), MAX_SURGE)


async def get_surge_multiplier(session: AsyncSession, city: str, now: datetime) -> Decimal:
    """Current surge for a city, from the ratio of waiting riders to free drivers."""
    cached = _cache.get(city)
    if cached and cached[0] > time.monotonic():
        return cached[1]

    window_start = now - timedelta(minutes=10)
    open_requests = await session.scalar(
        select(func.count(Ride.id))
        .join(Location, Location.id == Ride.pickup_location_id)
        .where(
            Ride.status == RideStatus.REQUESTED,
            Ride.requested_at >= window_start,
            Location.city == city,
        )
    )
    available_drivers = await session.scalar(
        select(func.count(Driver.id))
        .join(DriverLocationLatest, DriverLocationLatest.driver_id == Driver.id)
        .where(Driver.status == DriverStatus.AVAILABLE, DriverLocationLatest.city == city)
    )

    multiplier = compute_multiplier(int(open_requests or 0), int(available_drivers or 0))
    _cache[city] = (time.monotonic() + CACHE_TTL_SECONDS, multiplier)
    return multiplier


def reset_surge_cache() -> None:
    _cache.clear()

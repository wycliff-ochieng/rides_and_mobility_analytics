"""Driver endpoints."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.enums import DriverStatus
from app.schemas import (
    DriverCreate,
    DriverEarningsOut,
    DriverLocationOut,
    DriverLocationPing,
    DriverOut,
    DriverStatusOut,
    DriverStatusUpdate,
    DriverVehicleAssign,
    DriverVehicleOut,
)
from app.services import people

router = APIRouter(prefix="/drivers", tags=["drivers"])


@router.post("", response_model=DriverOut, status_code=status.HTTP_201_CREATED)
async def create_driver(
    payload: DriverCreate, session: AsyncSession = Depends(get_session)
) -> DriverOut:
    """Onboard a driver. Licences are unique; a new driver starts offline."""
    return await people.create_driver(session, payload.name, payload.license_number)


@router.get("", response_model=list[DriverOut])
async def list_drivers(
    driver_status: DriverStatus | None = Query(None, alias="status"),
    city: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> list[DriverOut]:
    return await people.list_drivers(
        session, status=driver_status, city=city, limit=limit, offset=offset
    )


@router.get("/{driver_id}", response_model=DriverOut)
async def get_driver(driver_id: int, session: AsyncSession = Depends(get_session)) -> DriverOut:
    return await people.get_driver(session, driver_id)


@router.post("/{driver_id}/status", response_model=DriverStatusOut)
async def set_driver_status(
    driver_id: int, payload: DriverStatusUpdate, session: AsyncSession = Depends(get_session)
) -> DriverStatusOut:
    """Go online (available) or offline. Idempotent."""
    driver = await people.set_driver_status(session, driver_id, payload.status == "online")
    return DriverStatusOut(id=driver.id, status=driver.status)


@router.post(
    "/{driver_id}/location", response_model=DriverLocationOut, status_code=status.HTTP_202_ACCEPTED
)
async def ping_location(
    driver_id: int, payload: DriverLocationPing, session: AsyncSession = Depends(get_session)
) -> DriverLocationOut:
    """Record the driver's last known position (drives dispatch and surge)."""
    return await people.ping_location(
        session,
        driver_id,
        latitude=payload.latitude,
        longitude=payload.longitude,
        city=payload.city,
        location_id=payload.location_id,
    )


@router.post(
    "/{driver_id}/vehicles", response_model=DriverVehicleOut, status_code=status.HTTP_201_CREATED
)
async def assign_vehicle(
    driver_id: int,
    payload: DriverVehicleAssign,
    session: AsyncSession = Depends(get_session),
) -> DriverVehicleOut:
    """Assign a vehicle, closing the previous assignment in the same transaction."""
    return await people.assign_vehicle(
        session,
        driver_id,
        vehicle_id=payload.vehicle_id,
        new_vehicle=payload.new_vehicle.model_dump() if payload.new_vehicle else None,
    )


@router.get("/{driver_id}/vehicles", response_model=list[DriverVehicleOut])
async def vehicle_history(
    driver_id: int, session: AsyncSession = Depends(get_session)
) -> list[DriverVehicleOut]:
    """Full assignment history for the driver (newest first), active one included."""
    return await people.vehicle_history(session, driver_id)


@router.get("/{driver_id}/earnings", response_model=DriverEarningsOut)
async def get_earnings(
    driver_id: int,
    start: datetime | None = Query(None, alias="from"),
    end: datetime | None = Query(None, alias="to"),
    session: AsyncSession = Depends(get_session),
) -> DriverEarningsOut:
    """Captured fares and tips for a driver, net of the platform fee."""
    return await people.driver_earnings(session, driver_id, start=start, end=end)

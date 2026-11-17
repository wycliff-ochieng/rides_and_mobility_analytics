"""Locations.

The simulator seeds thousands of locations directly; this router exists so a
fresh database can be driven through the public API too.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import ConflictError, NotFoundError
from app.models import Location
from app.schemas import LocationCreate, LocationOut

router = APIRouter(prefix="/locations", tags=["locations"])


@router.post("", response_model=LocationOut, status_code=status.HTTP_201_CREATED)
async def create_location(
    payload: LocationCreate, session: AsyncSession = Depends(get_session)
) -> LocationOut:
    location = Location(**payload.model_dump())
    session.add(location)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("that address already exists", code="location_exists") from exc
    await session.commit()
    return LocationOut.model_validate(location)


@router.get("/{location_id}", response_model=LocationOut)
async def get_location(
    location_id: int, session: AsyncSession = Depends(get_session)
) -> LocationOut:
    location = await session.get(Location, location_id)
    if location is None:
        raise NotFoundError(f"location {location_id} not found")
    return LocationOut.model_validate(location)


@router.get("", response_model=list[LocationOut])
async def list_locations(
    city: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> list[LocationOut]:
    stmt = select(Location).order_by(Location.id)
    if city:
        stmt = stmt.where(Location.city == city)
    rows = (await session.scalars(stmt.limit(limit).offset(offset))).all()
    return [LocationOut.model_validate(row) for row in rows]

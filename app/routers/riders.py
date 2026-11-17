"""Rider endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.schemas import RiderCreate, RiderHistoryOut, RiderOut
from app.services import people

router = APIRouter(prefix="/riders", tags=["riders"])


@router.post("", response_model=RiderOut, status_code=status.HTTP_201_CREATED)
async def create_rider(payload: RiderCreate, session: AsyncSession = Depends(get_session)) -> RiderOut:
    """Register a rider. Email and phone are unique."""
    return await people.create_rider(session, payload.name, payload.email, payload.phone)


@router.get("/{rider_id}", response_model=RiderOut)
async def get_rider(rider_id: int, session: AsyncSession = Depends(get_session)) -> RiderOut:
    return await people.get_rider(session, rider_id)


@router.get("/{rider_id}/rides", response_model=RiderHistoryOut)
async def get_rider_rides(
    rider_id: int,
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> RiderHistoryOut:
    """Ride history plus lifetime aggregates for the rider."""
    return await people.rider_history(session, rider_id, limit=limit, offset=offset)

"""FastAPI application factory."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import dispose_engine, ping
from app.errors import ConflictError, DomainError
from app.logging import RequestContextMiddleware, configure_logging, request_id_ctx
from app.routers import drivers, locations, riders, rides
from app.schemas import ErrorResponse, HealthOut

STARTED_AT = time.monotonic()


@asynccontextmanager
async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
    configure_logging()
    yield
    await dispose_engine()


def _error(status_code: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    body = ErrorResponse.model_validate(
        {
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
                "request_id": request_id_ctx.get(),
            }
        }
    )
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"))


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "OLTP backend for RideWave, a ride-sharing platform.\n\n"
            "* Rides follow a strict state machine: requested → accepted → in_progress → completed,\n"
            "  with cancellation allowed before completion.\n"
            "* Ride acceptance is concurrency-safe (`FOR UPDATE SKIP LOCKED`).\n"
            "* Payments are idempotent via the `Idempotency-Key` header.\n"
        ),
        lifespan=lifespan,
    )

    app.add_middleware(RequestContextMiddleware)

    app.include_router(riders.router)
    app.include_router(drivers.router)
    app.include_router(locations.router)
    app.include_router(rides.router)

    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Keep only JSON-safe fields: pydantic embeds the original exception in
        # ``ctx``, which is not serialisable.
        errors = [
            {
                "location": list(err.get("loc", ())),
                "message": err.get("msg", "invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return _error(422, "validation_error", "request payload is invalid", {"errors": errors})

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(_: Request, exc: IntegrityError) -> JSONResponse:
        # Services translate the expected conflicts; this is the safety net.
        return _error(409, "conflict", "the request violates a database constraint")

    @app.exception_handler(Exception)
    async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
        return _error(500, "internal_error", "internal server error")

    @app.get("/health", response_model=HealthOut, tags=["meta"])
    async def health() -> HealthOut:
        try:
            await ping()
            db = "ok"
        except Exception:  # pragma: no cover - only on a broken database
            db = "unavailable"
        return HealthOut(
            status="ok" if db == "ok" else "degraded",
            database=db,
            version=settings.app_version,
            uptime_seconds=round(time.monotonic() - STARTED_AT, 2),
        )

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {"service": settings.app_name, "docs": "/docs", "health": "/health"}

    return app


app = create_app()

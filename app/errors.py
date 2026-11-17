"""Domain errors mapped to HTTP responses by the handlers in app.main."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """Base class for expected, client-facing failures."""

    status_code = 400
    code = "domain_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class NotFoundError(DomainError):
    status_code = 404
    code = "not_found"


class ForbiddenError(DomainError):
    status_code = 403
    code = "forbidden"


class ConflictError(DomainError):
    status_code = 409
    code = "conflict"


class InvalidTransitionError(ConflictError):
    code = "invalid_transition"

    def __init__(self, message: str, *, current: str, target: str) -> None:
        super().__init__(message, details={"current_status": current, "target_status": target})


class UnprocessableError(DomainError):
    status_code = 422
    code = "unprocessable"

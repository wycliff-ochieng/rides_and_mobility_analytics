"""Domain enumerations.

All values are lowercase strings so they line up exactly with the PostgreSQL
enum labels, the DBML documentation and the warehouse extract.
"""

from enum import Enum

from app.errors import InvalidTransitionError


class DriverStatus(str, Enum):
    OFFLINE = "offline"
    AVAILABLE = "available"
    ON_TRIP = "on_trip"
    SUSPENDED = "suspended"


class RideStatus(str, Enum):
    REQUESTED = "requested"
    ACCEPTED = "accepted"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class PaymentMethod(str, Enum):
    CARD = "card"
    WALLET = "wallet"
    CASH = "cash"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    FAILED = "failed"
    REFUNDED = "refunded"


class CancelledBy(str, Enum):
    RIDER = "rider"
    DRIVER = "driver"
    SYSTEM = "system"


class VehicleTier(str, Enum):
    """Derived pricing tier. Never stored: it is a pure function of the vehicle."""

    ECONOMY = "economy"
    COMFORT = "comfort"
    PREMIUM = "premium"


#: Legal ride transitions. Everything else is a 409.
RIDE_TRANSITIONS: dict[RideStatus, frozenset[RideStatus]] = {
    RideStatus.REQUESTED: frozenset({RideStatus.ACCEPTED, RideStatus.CANCELLED}),
    RideStatus.ACCEPTED: frozenset({RideStatus.IN_PROGRESS, RideStatus.CANCELLED}),
    RideStatus.IN_PROGRESS: frozenset({RideStatus.COMPLETED, RideStatus.CANCELLED}),
    RideStatus.COMPLETED: frozenset(),
    RideStatus.CANCELLED: frozenset(),
}

#: Statuses that keep a driver busy (at most one such ride per driver).
ACTIVE_RIDE_STATUSES = (RideStatus.ACCEPTED, RideStatus.IN_PROGRESS)


def ensure_transition(current: RideStatus | str, target: RideStatus | str) -> None:
    """Raise unless the ride state machine allows ``current -> target``.

    Shared by the API (where it becomes a 409) and the simulator (which must
    never build a lifecycle the API could not have produced).
    """
    source = RideStatus(current)
    destination = RideStatus(target)
    if destination in RIDE_TRANSITIONS[source]:
        return
    raise InvalidTransitionError(
        f"cannot move ride from '{source.value}' to '{destination.value}'",
        current=source.value,
        target=destination.value,
    )

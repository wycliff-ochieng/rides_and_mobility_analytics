"""Simulated payment gateway policy.

The API and the simulator must agree on when a charge fails; otherwise the
warehouse reports a failure rate the application never produced. The decision
lives here, and each caller supplies its own randomness: the API uses the
module-level ``random``, the simulator its seeded RNG.
"""

from __future__ import annotations

import random

from app.config import settings
from app.enums import PaymentMethod

FAILURE_REASONS = (
    "card_declined",
    "insufficient_funds",
    "gateway_timeout",
    "issuer_unavailable",
)


def authorise(method: PaymentMethod, rng=None) -> str | None:
    """Return a failure reason, or ``None`` when the charge is approved.

    Cash never touches the gateway, so it never fails, whatever the configured
    failure rate is.
    """
    if method == PaymentMethod.CASH:
        return None
    source = rng if rng is not None else random
    if source.random() >= settings.payment_failure_rate:
        return None
    return source.choice(FAILURE_REASONS)

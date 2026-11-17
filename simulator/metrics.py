"""Simulator metrics: in-memory counters exposed as Prometheus text."""

from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass, field


#: Counters that are always reported, even before they are first incremented.
BASE_COUNTERS = (
    "rides_requested",
    "rides_completed",
    "rides_cancelled",
    "rides_no_driver",
    "rides_driver_cancelled",
    "requests_skipped",
    "ride_requests_rejected",
    "payments_captured",
    "payments_failed",
    "payments_refunded",
    "payments_retried",
    "ratings",
    "vehicle_swaps",
    "ride_flow_errors",
)


@dataclass
class Metrics:
    started_at: float = field(default_factory=time.monotonic)
    sim_now: str = ""
    counters: Counter = field(default_factory=Counter)
    gauges: dict[str, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def incr(self, name: str, value: int = 1) -> None:
        with self._lock:
            self.counters[name] += value

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self.gauges[name] = value

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            data: dict[str, object] = {key: self.counters.get(key, 0) for key in BASE_COUNTERS}
            data.update(self.counters)
            data.update(self.gauges)
            requested = data["rides_requested"]
            cancelled = data["rides_cancelled"]
            completed = data["rides_completed"]
            data.update(
                {
                    "sim_time": self.sim_now,
                    "cancel_rate": round(cancelled / requested, 4) if requested else 0.0,
                    "completion_rate": round(completed / requested, 4) if requested else 0.0,
                    "payment_failure_rate": round(
                        self.counters["payments_failed"]
                        / max(1, self.counters["payments_captured"]),
                        4,
                    ),
                    "uptime_seconds": round(time.monotonic() - self.started_at, 1),
                }
            )
            return data

    def prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for name, value in sorted(self.counters.items()):
                metric = f"ridewave_sim_{name}_total"
                lines.append(f"# TYPE {metric} counter")
                lines.append(f"{metric} {value}")
            for name, value in sorted(self.gauges.items()):
                metric = f"ridewave_sim_{name}"
                lines.append(f"# TYPE {metric} gauge")
                lines.append(f"{metric} {value}")
        return "\n".join(lines) + "\n"

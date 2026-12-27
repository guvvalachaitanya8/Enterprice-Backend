"""Lightweight in-process request and error metrics collector."""

import threading
from dataclasses import dataclass, field


@dataclass(slots=True)
class MetricsSnapshot:
    """Immutable snapshot of basic process-level operational metrics."""

    request_count: int
    error_5xx_count: int
    error_4xx_count: int
    total_latency_ms: float
    average_latency_ms: float
    requests_by_status_class: dict[str, int] = field(default_factory=dict)


class MetricsCollector:
    """Thread-safe counter store for request count, latency, and error rates.

    Designed for low-overhead instrumentation without adding heavy monitoring
    dependencies. External scrapers (Prometheus / OpenTelemetry) can wrap or
    replace this collector in production deployments.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._request_count = 0
        self._error_5xx_count = 0
        self._error_4xx_count = 0
        self._total_latency_ms = 0.0
        self._by_class: dict[str, int] = {}

    def record_request(self, *, status_code: int, duration_ms: float) -> None:
        status_class = f"{status_code // 100}xx"
        with self._lock:
            self._request_count += 1
            self._total_latency_ms += max(duration_ms, 0.0)
            self._by_class[status_class] = self._by_class.get(status_class, 0) + 1
            if status_code >= 500:
                self._error_5xx_count += 1
            elif status_code >= 400:
                self._error_4xx_count += 1

    def snapshot(self) -> MetricsSnapshot:
        with self._lock:
            avg = (
                round(self._total_latency_ms / self._request_count, 2)
                if self._request_count > 0
                else 0.0
            )
            return MetricsSnapshot(
                request_count=self._request_count,
                error_5xx_count=self._error_5xx_count,
                error_4xx_count=self._error_4xx_count,
                total_latency_ms=round(self._total_latency_ms, 2),
                average_latency_ms=avg,
                requests_by_status_class=dict(self._by_class),
            )

    def reset(self) -> None:
        with self._lock:
            self._request_count = 0
            self._error_5xx_count = 0
            self._error_4xx_count = 0
            self._total_latency_ms = 0.0
            self._by_class.clear()


metrics_collector = MetricsCollector()

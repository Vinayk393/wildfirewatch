"""Structured JSON logging, OpenTelemetry tracing, and Prometheus metrics."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HTTP_REQUESTS_TOTAL = Counter(
    "wildfirewatch_http_requests_total",
    "Total HTTP requests handled by the API.",
    ["method", "path", "status_code"],
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "wildfirewatch_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["method", "path"],
)
QUEUE_DEPTH = Gauge(
    "wildfirewatch_queue_depth",
    "Current number of clustering jobs by status.",
    ["status"],
)
DLQ_DEPTH = Gauge(
    "wildfirewatch_dlq_depth",
    "Current number of dead-lettered clustering jobs.",
)
JOB_RETRIES_TOTAL = Counter(
    "wildfirewatch_job_retries_total",
    "Total clustering job retries scheduled.",
    ["reason"],
)
JOB_DEAD_LETTERED_TOTAL = Counter(
    "wildfirewatch_job_dead_lettered_total",
    "Total clustering jobs moved to the dead letter queue.",
)
JOB_REPLAYED_TOTAL = Counter(
    "wildfirewatch_job_replayed_total",
    "Total dead-lettered jobs replayed back to the queue.",
)
JOB_DURATION_SECONDS = Histogram(
    "wildfirewatch_job_duration_seconds",
    "Worker clustering job processing duration in seconds.",
    ["method", "status"],
)

_TRACING_CONFIGURED = False


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON with active OpenTelemetry trace context."""

    _EXTRA_KEYS = ("job_id", "worker_id", "outcome", "method", "path", "status_code", "duration_ms")

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        span = trace.get_current_span()
        ctx = span.get_span_context() if span is not None else None
        if ctx is not None and ctx.is_valid:
            payload["trace_id"] = format(ctx.trace_id, "032x")
            payload["span_id"] = format(ctx.span_id, "016x")
        for key in self._EXTRA_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str | None = None) -> None:
    """Configure root logging to emit structured JSON."""
    log_level = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    root = logging.getLogger()
    root.setLevel(log_level)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())
    root.handlers = [handler]


def configure_tracing(service_name: str = "wildfirewatch-api") -> trace.TracerProvider:
    """Initialize an OpenTelemetry TracerProvider once per process."""
    global _TRACING_CONFIGURED
    if not _TRACING_CONFIGURED:
        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        trace.set_tracer_provider(provider)
        _TRACING_CONFIGURED = True
    return trace.get_tracer_provider()  # type: ignore[return-value]


def get_tracer(name: str) -> trace.Tracer:
    return trace.get_tracer(name)


def refresh_queue_metrics(connection: Any) -> None:
    """Query live queue and DLQ counts into Prometheus gauges."""
    known_statuses = ("queued", "running", "succeeded", "failed", "dead_lettered")
    counts = {status: 0 for status in known_statuses}
    rows = connection.execute(
        "SELECT status, count(*) AS total FROM clustering_jobs GROUP BY status"
    ).fetchall()
    for row in rows:
        counts[row["status"]] = int(row["total"])
    for status, total in counts.items():
        QUEUE_DEPTH.labels(status=status).set(total)

    dlq_row = connection.execute("SELECT count(*) AS total FROM clustering_dlq").fetchone()
    DLQ_DEPTH.set(int(dlq_row["total"]) if dlq_row is not None else 0)


def render_prometheus_metrics() -> tuple[bytes, str]:
    """Serialize Prometheus metrics for the /metrics endpoint."""
    return generate_latest(), CONTENT_TYPE_LATEST

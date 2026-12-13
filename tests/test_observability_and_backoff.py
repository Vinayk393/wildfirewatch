"""Unit tests for exponential backoff with jitter, JSON logging, and health/metrics endpoints."""

from __future__ import annotations

import json
import logging
from fastapi.testclient import TestClient

from wildfirewatch.clustering_queue import compute_backoff_seconds
from wildfirewatch.main import app
from wildfirewatch.observability import JsonLogFormatter, configure_tracing, get_tracer


def test_exponential_backoff_with_jitter_bounds() -> None:
    for attempt, expected_base in [(1, 2.0), (2, 4.0), (3, 8.0), (4, 16.0)]:
        samples = [
            compute_backoff_seconds(attempt, base_seconds=2.0, max_seconds=60.0, jitter_ratio=0.25)
            for _ in range(25)
        ]
        assert all(expected_base <= s <= expected_base * 1.25 for s in samples)
    capped = compute_backoff_seconds(10, base_seconds=2.0, max_seconds=30.0, jitter_ratio=0.0)
    assert capped == 30.0


def test_json_log_formatter_includes_otel_trace_and_extra_fields() -> None:
    configure_tracing("wildfirewatch-test")
    tracer = get_tracer("wildfirewatch.test")
    formatter = JsonLogFormatter()
    with tracer.start_as_current_span("test.span"):
        record = logging.LogRecord(
            name="wildfirewatch.worker",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="job processed",
            args=(),
            exc_info=None,
        )
        record.job_id = "job-123"
        record.worker_id = "worker-1"
        parsed = json.loads(formatter.format(record))
    assert parsed["message"] == "job processed"
    assert parsed["job_id"] == "job-123"
    assert parsed["worker_id"] == "worker-1"
    assert len(parsed["trace_id"]) == 32
    assert len(parsed["span_id"]) == 16


def test_healthz_readyz_and_metrics_endpoints(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as client:
        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json() == {"status": "ok"}

        rz = client.get("/readyz")
        assert rz.status_code == 503

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "wildfirewatch_http_requests_total" in metrics.text

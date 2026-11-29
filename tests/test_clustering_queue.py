from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from wildfirewatch.clustering_queue import (
    IdempotencyConflict,
    canonical_request_fingerprint,
    enqueue_clustering_job,
)


class Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row

    def fetchone(self) -> dict[str, Any] | None:
        return self.row


class QueueDouble:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.inserts = 0

    def execute(self, sql: str, params: tuple[Any, ...]) -> Result:
        if "INSERT INTO clustering_jobs" in sql:
            self.inserts += 1
            job_id, key, fingerprint, dataset_id, method, distance, seconds, version, attempts = params
            if key in self.jobs:
                return Result(None)
            job = {
                "job_id": job_id,
                "request_fingerprint": fingerprint,
                "dataset_id": dataset_id,
                "method": method,
                "max_distance_m": distance,
                "max_time_delta_seconds": seconds,
                "algorithm_version": version,
                "status": "queued",
                "attempts": 0,
                "max_attempts": attempts,
                "created_at": datetime.now(timezone.utc),
            }
            self.jobs[key] = job
            return Result(job)
        key = params[0]
        return Result(self.jobs.get(key))


def test_duplicate_idempotency_key_returns_same_queued_job() -> None:
    connection = QueueDouble()
    arguments = {
        "idempotency_key": "client-request-1",
        "method": "connected_components",
        "max_distance_m": 1000.0,
        "max_time_delta_seconds": 3600.0,
    }
    first, first_created = enqueue_clustering_job(connection, **arguments)
    retry, retry_created = enqueue_clustering_job(connection, **arguments)

    assert first_created is True
    assert retry_created is False
    assert first["job_id"] == retry["job_id"]
    assert first["request_fingerprint"] == canonical_request_fingerprint(
        method="connected_components",
        max_distance_m=1000,
        max_time_delta_seconds=3600,
    )
    assert len(connection.jobs) == 1


def test_fingerprint_normalizes_numeric_json_forms() -> None:
    integer_form = canonical_request_fingerprint(
        method="bounded_diameter", max_distance_m=1000, max_time_delta_seconds=21600,
    )
    float_form = canonical_request_fingerprint(
        method="bounded_diameter", max_distance_m=1000.0, max_time_delta_seconds=21600.0,
    )
    assert integer_form == float_form


def test_dataset_selection_is_part_of_request_fingerprint() -> None:
    imported = canonical_request_fingerprint(
        method="bounded_diameter", max_distance_m=1000, max_time_delta_seconds=21600,
    )
    synthetic = canonical_request_fingerprint(
        method="bounded_diameter", max_distance_m=1000, max_time_delta_seconds=21600,
        dataset_id="cbbbfcb4-43b0-5c02-a508-3a88c2f42d46",
    )
    assert imported != synthetic


def test_idempotency_key_rejects_different_parameters() -> None:
    connection = QueueDouble()
    enqueue_clustering_job(
        connection,
        idempotency_key="client-request-1",
        method="connected_components",
        max_distance_m=1000.0,
        max_time_delta_seconds=3600.0,
    )
    with pytest.raises(IdempotencyConflict):
        enqueue_clustering_job(
            connection,
            idempotency_key="client-request-1",
            method="bounded_diameter",
            max_distance_m=1000.0,
            max_time_delta_seconds=3600.0,
        )

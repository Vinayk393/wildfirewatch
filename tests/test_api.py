from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
import pytest

from wildfirewatch import main


class EmptyResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []

    def fetchone(self) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class ReadOnlyConnection:
    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple[Any, ...] | list[Any] | None]] = []

    def execute(self, statement: str, parameters: Any = None) -> EmptyResult:
        self.statements.append((statement, parameters))
        return EmptyResult()


def test_detections_endpoint_applies_bbox_and_pagination(monkeypatch: Any) -> None:
    connection = ReadOnlyConnection()

    @contextmanager
    def connection_context():
        yield connection

    monkeypatch.setattr(main, "database_connection", connection_context)
    response = main.list_detections(limit=25, offset=10, bbox="-125,32,-114,42")
    assert response == []
    statement, parameters = connection.statements[0]
    assert "ST_Intersects" in statement
    assert parameters == [-125.0, 32.0, -114.0, 42.0, 25, 10]


def test_perimeters_endpoint_rejects_invalid_bbox() -> None:
    with pytest.raises(HTTPException) as error:
        main.list_perimeters(limit=100, offset=0, bbox="-125,42,-114,32")
    assert error.value.status_code == 422


def test_clustering_run_endpoint_returns_saved_candidate_group_details(monkeypatch: Any) -> None:
    run_id = uuid4()
    start = datetime(2025, 1, 22, 12, tzinfo=timezone.utc)
    run = {
        "run_id": run_id,
        "method": "bounded_diameter",
        "max_distance_m": 250.0,
        "max_time_delta_seconds": 3600.0,
        "algorithm_version": "candidate-clustering-v1",
        "created_at": start,
        "detection_count": 2,
        "group_count": 1,
        "singleton_count": 0,
    }
    group = {
        "candidate_id": "candidate-abc123",
        "detection_count": 2,
        "start_time": start,
        "end_time": start + timedelta(minutes=5),
        "west": -118.61,
        "south": 34.49,
        "east": -118.59,
        "north": 34.51,
        "detection_hashes": ["a", "b"],
    }
    job = {
        "job_id": run_id,
        "dataset_id": None,
        "status": "succeeded",
        "method": "bounded_diameter",
        "max_distance_m": 250.0,
        "max_time_delta_seconds": 3600.0,
        "algorithm_version": "candidate-clustering-v1",
        "created_at": start,
        "started_at": start,
        "finished_at": start + timedelta(minutes=1),
        "attempts": 1,
        "max_attempts": 3,
        "last_error": None,
    }
    connection = ReadOnlyConnection()

    def execute(sql: str, parameters: Any = None) -> EmptyResult:
        if "FROM clustering_jobs" in sql:
            return EmptyResult([job])
        if "FROM clustering_runs" in sql:
            return EmptyResult([run])
        return EmptyResult([group])

    connection.execute = execute  # type: ignore[method-assign]

    @contextmanager
    def connection_context():
        yield connection

    monkeypatch.setattr(main, "database_connection", connection_context)
    response = main.get_clustering_run(run_id)
    assert response["job"]["status"] == "succeeded"
    assert response["run"]["run_id"] == run_id
    assert response["candidate_groups"] == [{
        "candidate_id": "candidate-abc123",
        "detection_count": 2,
        "start_time": start,
        "end_time": start + timedelta(minutes=5),
        "time_span_seconds": 300.0,
        "geographic_bounds": {"west": -118.61, "south": 34.49, "east": -118.59, "north": 34.51},
        "detection_hashes": ["a", "b"],
    }]

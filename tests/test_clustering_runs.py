from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from wildfirewatch.clustering_runs import ALGORITHM_VERSION, run_clustering


class Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class PersistingConnection:
    def __init__(self) -> None:
        start = datetime(2025, 1, 22, 12, tzinfo=timezone.utc)
        self.detections = [
            {"detection_hash": "a", "acquired_at": start, "latitude": 34.5, "longitude": -118.60},
            {"detection_hash": "b", "acquired_at": start + timedelta(minutes=4), "latitude": 34.5, "longitude": -118.5995},
            {"detection_hash": "c", "acquired_at": start + timedelta(minutes=8), "latitude": 34.5, "longitude": -118.5990},
        ]
        self.runs: list[tuple[Any, ...]] = []
        self.groups: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None) -> Result:
        if "FROM firms_detections" in sql:
            return Result(self.detections)
        if "INSERT INTO clustering_runs" in sql:
            self.runs.append(params)
            return Result([])
        if "INSERT INTO candidate_groups" in sql:
            self.groups.append(params)
            return Result([])
        raise AssertionError(f"unexpected SQL: {sql}")


def test_repeated_runs_are_deterministic_for_same_inputs_and_parameters() -> None:
    connection = PersistingConnection()
    fixed_created_at = datetime(2025, 2, 1, tzinfo=timezone.utc)
    parameters = {
        "method": "bounded_diameter",
        "max_distance_m": 60,
        "max_time_delta_seconds": 3600,
        "created_at": fixed_created_at,
    }
    first = run_clustering(connection, run_id=uuid4(), **parameters)
    second = run_clustering(connection, run_id=uuid4(), **parameters)

    assert first["candidate_groups"] == second["candidate_groups"]
    assert first["group_count"] == second["group_count"]
    assert first["singleton_count"] == second["singleton_count"]
    assert first["detection_count"] == second["detection_count"] == 3
    assert first["algorithm_version"] == second["algorithm_version"] == ALGORITHM_VERSION
    assert len(connection.runs) == 2
    assert len(connection.groups) == first["group_count"] + second["group_count"]
    assert sorted(group["detection_count"] for group in first["candidate_groups"]) == [1, 2]

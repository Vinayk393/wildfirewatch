"""Persist reproducible clustering runs over imported FIRMS detections."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from uuid import UUID, uuid4

from wildfirewatch.clustering import CandidateIncident, cluster_detections, cluster_detections_bounded


ALGORITHM_VERSION = "candidate-clustering-v1"
METHODS = {
    "connected_components": cluster_detections,
    "bounded_diameter": cluster_detections_bounded,
}


def run_clustering(
    connection: Any,
    *,
    method: str,
    max_distance_m: float,
    max_time_delta_seconds: float,
    run_id: UUID | None = None,
    created_at: datetime | None = None,
    detection_rows: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Cluster imported detections, persist the run and candidate group summaries."""
    cluster = METHODS.get(method)
    if cluster is None:
        raise ValueError("unsupported clustering method")
    if not math.isfinite(max_distance_m) or max_distance_m <= 0:
        raise ValueError("max_distance_m must be positive and finite")
    if not math.isfinite(max_time_delta_seconds) or max_time_delta_seconds <= 0:
        raise ValueError("max_time_delta_seconds must be positive and finite")
    run_id = run_id or uuid4()
    created_at = created_at or datetime.now(timezone.utc)
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")
    created_at = created_at.astimezone(timezone.utc)
    detections = list(detection_rows) if detection_rows is not None else connection.execute(
        """SELECT detection_hash, acquired_at, latitude, longitude
           FROM firms_detections ORDER BY acquired_at, detection_hash"""
    ).fetchall()
    candidates: list[CandidateIncident] = cluster(
        detections,
        max_distance_m=max_distance_m,
        max_time_delta=timedelta(seconds=max_time_delta_seconds),
    )

    coordinates = {
        row["detection_hash"]: (float(row["longitude"]), float(row["latitude"]))
        for row in detections
    }
    groups: list[dict[str, Any]] = []
    for candidate in candidates:
        points = [coordinates[item] for item in candidate.detection_hashes]
        groups.append({
            "candidate_id": candidate.candidate_id,
            "detection_count": candidate.detection_count,
            "start_time": candidate.start_time,
            "end_time": candidate.end_time,
            "bounds": {
                "west": min(point[0] for point in points),
                "south": min(point[1] for point in points),
                "east": max(point[0] for point in points),
                "north": max(point[1] for point in points),
            },
            "detection_hashes": list(candidate.detection_hashes),
        })

    singleton_count = sum(group["detection_count"] == 1 for group in groups)
    connection.execute(
        """INSERT INTO clustering_runs
           (run_id, method, max_distance_m, max_time_delta_seconds, algorithm_version,
            created_at, detection_count, group_count, singleton_count)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            run_id, method, max_distance_m, max_time_delta_seconds, ALGORITHM_VERSION,
            created_at, len(detections), len(groups), singleton_count,
        ),
    )
    for group in groups:
        bounds = group["bounds"]
        connection.execute(
            """INSERT INTO candidate_groups
               (run_id, candidate_id, detection_count, start_time, end_time,
                west, south, east, north, detection_hashes)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)""",
            (
                run_id, group["candidate_id"], group["detection_count"],
                group["start_time"], group["end_time"], bounds["west"], bounds["south"],
                bounds["east"], bounds["north"], json.dumps(group["detection_hashes"]),
            ),
        )

    return {
        "run_id": run_id,
        "method": method,
        "max_distance_m": max_distance_m,
        "max_time_delta_seconds": max_time_delta_seconds,
        "algorithm_version": ALGORITHM_VERSION,
        "created_at": created_at,
        "detection_count": len(detections),
        "group_count": len(groups),
        "singleton_count": singleton_count,
        "candidate_groups": groups,
    }

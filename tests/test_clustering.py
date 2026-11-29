from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from wildfirewatch.clustering import cluster_detections, cluster_detections_bounded, haversine_meters


def detection(identity: str, minute: int, longitude: float) -> dict[str, object]:
    return {
        "detection_hash": identity,
        "acquired_at": datetime(2025, 1, 22, 12, tzinfo=timezone.utc) + timedelta(minutes=minute),
        "latitude": 34.5,
        "longitude": longitude,
    }


def test_groups_by_distance_and_time_with_transitive_components() -> None:
    observations = [
        detection("a", 0, -118.60),
        detection("b", 50, -118.5995),
        detection("c", 100, -118.5990),
        detection("d", 20, -118.50),
    ]
    groups = cluster_detections(
        observations,
        max_distance_m=100,
        max_time_delta=timedelta(hours=1),
    )
    assert sorted(group.detection_count for group in groups) == [1, 3]
    three = next(group for group in groups if group.detection_count == 3)
    assert three.end_time - three.start_time == timedelta(minutes=100)
    assert three.candidate_id.startswith("candidate-")


def test_bounded_method_prevents_three_point_single_link_chain() -> None:
    chain = [
        detection("a", 0, -118.6000),
        detection("b", 5, -118.5995),
        detection("c", 10, -118.5990),
    ]
    limit = 60
    assert haversine_meters(34.5, -118.6000, 34.5, -118.5995) < limit
    assert haversine_meters(34.5, -118.5995, 34.5, -118.5990) < limit
    assert haversine_meters(34.5, -118.6000, 34.5, -118.5990) > limit

    baseline = cluster_detections(
        chain, max_distance_m=limit, max_time_delta=timedelta(hours=1),
    )
    bounded = cluster_detections_bounded(
        chain, max_distance_m=limit, max_time_delta=timedelta(hours=1),
    )
    assert [group.detection_count for group in baseline] == [3]
    assert sorted(group.detection_count for group in bounded) == [1, 2]
    assert all(
        haversine_meters(
            34.5,
            float(next(item for item in chain if item["detection_hash"] == left)["longitude"]),
            34.5,
            float(next(item for item in chain if item["detection_hash"] == right)["longitude"]),
        ) <= limit
        for group in bounded
        for i, left in enumerate(group.detection_hashes)
        for right in group.detection_hashes[i + 1:]
    )


def test_distance_and_time_thresholds_change_grouping() -> None:
    observations = [
        detection("a", 0, -118.60),
        detection("b", 10, -118.59),
    ]
    close = cluster_detections(observations, max_distance_m=100, max_time_delta=timedelta(hours=1))
    far = cluster_detections(observations, max_distance_m=1500, max_time_delta=timedelta(hours=1))
    late = cluster_detections(observations, max_distance_m=1500, max_time_delta=timedelta(minutes=5))
    assert len(close) == 2
    assert len(far) == 1
    assert len(late) == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_distance_m": 0, "max_time_delta": timedelta(hours=1)},
        {"max_distance_m": 100, "max_time_delta": timedelta(0)},
    ],
)
def test_invalid_clustering_thresholds_are_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        cluster_detections([], **kwargs)  # type: ignore[arg-type]


def test_duplicate_hashes_are_rejected() -> None:
    repeated = [detection("same", 0, -118.6), detection("same", 1, -118.6)]
    with pytest.raises(ValueError, match="unique hash"):
        cluster_detections(repeated, max_distance_m=100, max_time_delta=timedelta(hours=1))

"""Small spatiotemporal grouping prototype; outputs are candidate incidents."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence


EARTH_RADIUS_METERS = 6_371_008.8


@dataclass(frozen=True)
class CandidateIncident:
    """A connected component of nearby detections, not a confirmed fire."""

    candidate_id: str
    detection_hashes: tuple[str, ...]
    start_time: datetime
    end_time: datetime
    center_latitude: float
    center_longitude: float

    @property
    def detection_count(self) -> int:
        return len(self.detection_hashes)


def haversine_meters(latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float) -> float:
    """Great-circle distance between WGS84 coordinates."""
    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_lat = lat_b - lat_a
    delta_lon = math.radians(longitude_b - longitude_a)
    a = math.sin(delta_lat / 2) ** 2 + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
    return 2 * EARTH_RADIUS_METERS * math.asin(min(1.0, math.sqrt(a)))


def _timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("each detection must have an aware acquired_at timestamp")
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("each detection must have an aware acquired_at timestamp")
    return result.astimezone(timezone.utc)


def cluster_detections(
    detections: Sequence[Mapping[str, Any]],
    *,
    max_distance_m: float,
    max_time_delta: timedelta,
) -> list[CandidateIncident]:
    """Group detections by single-link connected components in space and time.

    Two detections are linked when their great-circle distance is no more than
    ``max_distance_m`` and their acquisition timestamps differ by no more than
    ``max_time_delta``. Links are transitive, so a component's total span or
    diameter can exceed either threshold. Singletons are retained as candidates.
    """
    if not math.isfinite(max_distance_m) or max_distance_m <= 0:
        raise ValueError("max_distance_m must be positive and finite")
    if max_time_delta.total_seconds() <= 0:
        raise ValueError("max_time_delta must be positive")

    normalized: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()
    for detection in detections:
        try:
            latitude = float(detection["latitude"])
            longitude = float(detection["longitude"])
            observation_hash = str(detection["detection_hash"])
            acquired_at = _timestamp(detection["acquired_at"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("each detection needs a hash, finite coordinates, and an aware timestamp") from None
        if (
            not observation_hash
            or observation_hash in seen_hashes
            or not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise ValueError("each detection needs a unique hash and valid finite coordinates")
        seen_hashes.add(observation_hash)
        normalized.append({
            "detection_hash": observation_hash,
            "latitude": latitude,
            "longitude": longitude,
            "acquired_at": acquired_at,
        })

    count = len(normalized)
    parents = list(range(count))
    ranks = [0] * count

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root == right_root:
            return
        if ranks[left_root] < ranks[right_root]:
            left_root, right_root = right_root, left_root
        parents[right_root] = left_root
        if ranks[left_root] == ranks[right_root]:
            ranks[left_root] += 1

    ordered_indexes = sorted(range(count), key=lambda i: normalized[i]["acquired_at"])
    max_seconds = max_time_delta.total_seconds()
    for position, left in enumerate(ordered_indexes):
        left_time = normalized[left]["acquired_at"]
        for right in ordered_indexes[position + 1:]:
            time_delta = (normalized[right]["acquired_at"] - left_time).total_seconds()
            if time_delta > max_seconds:
                break
            if haversine_meters(
                normalized[left]["latitude"], normalized[left]["longitude"],
                normalized[right]["latitude"], normalized[right]["longitude"],
            ) <= max_distance_m:
                union(left, right)

    components: dict[int, list[dict[str, Any]]] = {}
    for index, item in enumerate(normalized):
        components.setdefault(find(index), []).append(item)

    candidates: list[CandidateIncident] = []
    for members in components.values():
        hashes = tuple(sorted(member["detection_hash"] for member in members))
        signature = hashlib.sha256("\n".join(hashes).encode("utf-8")).hexdigest()[:12]
        times = [member["acquired_at"] for member in members]
        candidates.append(CandidateIncident(
            candidate_id=f"candidate-{signature}",
            detection_hashes=hashes,
            start_time=min(times),
            end_time=max(times),
            center_latitude=sum(member["latitude"] for member in members) / len(members),
            center_longitude=sum(member["longitude"] for member in members) / len(members),
        ))
    return sorted(candidates, key=lambda candidate: (candidate.start_time, candidate.candidate_id))


def cluster_detections_bounded(
    detections: Sequence[Mapping[str, Any]],
    *,
    max_distance_m: float,
    max_time_delta: timedelta,
) -> list[CandidateIncident]:
    """Greedily form groups whose pairwise diameter and total time span fit limits.

    Detections are processed in acquired-time/hash order and assigned to the first
    group for which every member is within ``max_distance_m`` and the resulting
    group's full time span is within ``max_time_delta``. This deterministic
    complete-link-style rule prevents single-link chains, though results can
    depend on the specified greedy ordering and are not fire identity labels.
    """
    if not math.isfinite(max_distance_m) or max_distance_m <= 0:
        raise ValueError("max_distance_m must be positive and finite")
    if max_time_delta.total_seconds() <= 0:
        raise ValueError("max_time_delta must be positive")

    # Reuse baseline validation and normalized candidate fields, then flatten
    # the candidates back into detections in a deterministic order.
    singles = cluster_detections(
        detections,
        max_distance_m=1e-6,
        max_time_delta=timedelta(microseconds=1),
    )
    by_hash = {str(item["detection_hash"]): item for item in detections}
    ordered = sorted(
        (by_hash[h] for group in singles for h in group.detection_hashes),
        key=lambda item: (_timestamp(item["acquired_at"]), str(item["detection_hash"])),
    )
    clusters: list[list[Mapping[str, Any]]] = []
    for item in ordered:
        item_time = _timestamp(item["acquired_at"])
        placed = False
        for group in clusters:
            group_times = [_timestamp(member["acquired_at"]) for member in group]
            if max(max(group_times), item_time) - min(min(group_times), item_time) > max_time_delta:
                continue
            if all(
                haversine_meters(
                    float(item["latitude"]), float(item["longitude"]),
                    float(member["latitude"]), float(member["longitude"]),
                ) <= max_distance_m
                for member in group
            ):
                group.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])

    result: list[CandidateIncident] = []
    for members in clusters:
        hashes = tuple(sorted(str(member["detection_hash"]) for member in members))
        signature = hashlib.sha256("\n".join(hashes).encode("utf-8")).hexdigest()[:12]
        times = [_timestamp(member["acquired_at"]) for member in members]
        result.append(CandidateIncident(
            candidate_id=f"candidate-{signature}",
            detection_hashes=hashes,
            start_time=min(times),
            end_time=max(times),
            center_latitude=sum(float(member["latitude"]) for member in members) / len(members),
            center_longitude=sum(float(member["longitude"]) for member in members) / len(members),
        ))
    return sorted(result, key=lambda candidate: (candidate.start_time, candidate.candidate_id))

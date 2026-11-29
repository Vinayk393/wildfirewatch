"""Compare candidate-group thresholds against the matched HUGHES perimeter."""

from __future__ import annotations

import argparse
import math
from datetime import timedelta
from pathlib import Path

from shapely.geometry import Point, shape

from wildfirewatch.clustering import (
    CandidateIncident,
    cluster_detections,
    cluster_detections_bounded,
    haversine_meters,
)
from wildfirewatch.importer import parse_calfire_json, parse_firms_csv


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIRMS = PROJECT_ROOT / "data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv"
DEFAULT_CALFIRE = PROJECT_ROOT / "data/raw/calfire/calfire_fire_perimeters_varied_sample_2026-11-29.json"
WEB_MERCATOR_RADIUS = 6_378_137.0


def _parse_csv_numbers(value: str, label: str) -> list[float]:
    try:
        numbers = [float(part.strip()) for part in value.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError(f"{label} must be comma-separated numbers") from None
    if not numbers or any(not math.isfinite(number) or number <= 0 for number in numbers):
        raise argparse.ArgumentTypeError(f"{label} values must be positive and finite")
    return numbers


def _to_web_mercator(longitude: float, latitude: float) -> tuple[float, float]:
    latitude = max(min(latitude, 85.05112878), -85.05112878)
    x = WEB_MERCATOR_RADIUS * math.radians(longitude)
    y = WEB_MERCATOR_RADIUS * math.log(math.tan(math.pi / 4 + math.radians(latitude) / 2))
    return x, y


def _summarize(
    candidates: list[CandidateIncident],
    inside: dict[str, bool],
    detections_by_hash: dict[str, dict],
) -> tuple[int, float, float, float, int, int]:
    singletons = sum(candidate.detection_count == 1 for candidate in candidates)
    largest = max((candidate.detection_count for candidate in candidates), default=0)
    total = sum(candidate.detection_count for candidate in candidates)
    largest_share = largest / total if total else 0.0
    maximum_span = max(
        ((candidate.end_time - candidate.start_time).total_seconds() / 3600 for candidate in candidates),
        default=0.0,
    )
    maximum_diameter = 0.0
    for candidate in candidates:
        points = [detections_by_hash[h] for h in candidate.detection_hashes]
        for index, left in enumerate(points):
            for right in points[index + 1:]:
                maximum_diameter = max(maximum_diameter, haversine_meters(
                    left["latitude"], left["longitude"], right["latitude"], right["longitude"],
                ))
    perimeter_groups = sum(any(inside.get(item, False) for item in candidate.detection_hashes) for candidate in candidates)
    interior_multimember = sum(
        inside.get(item, False)
        for candidate in candidates if candidate.detection_count > 1
        for item in candidate.detection_hashes
    )
    return singletons, largest_share, maximum_diameter, maximum_span, perimeter_groups, interior_multimember


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare provisional spatial and temporal grouping settings")
    parser.add_argument("--firms", type=Path, nargs="+", default=[DEFAULT_FIRMS])
    parser.add_argument("--calfire", type=Path, default=DEFAULT_CALFIRE)
    parser.add_argument("--fire-name", default="HUGHES")
    parser.add_argument("--fire-year", type=int, default=2025)
    parser.add_argument("--distances-m", default="250,1000,5000")
    parser.add_argument("--windows-hours", default="1,6,24")
    args = parser.parse_args(argv)
    distances = _parse_csv_numbers(args.distances_m, "distances-m")
    windows = _parse_csv_numbers(args.windows_hours, "windows-hours")

    detections = [
        detection
        for firms_path in args.firms
        for detection in parse_firms_csv(firms_path)
    ]
    perimeters = parse_calfire_json(args.calfire)
    perimeter = next((
        record for record in perimeters
        if (record.get("fire_name") or "").casefold() == args.fire_name.casefold()
        and record.get("fire_year") == args.fire_year
    ), None)
    if perimeter is None:
        parser.error("selected CAL FIRE perimeter was not found in the local sample")

    perimeter_geometry = shape(perimeter["geometry_geojson"])
    inside = {}
    for detection in detections:
        x, y = _to_web_mercator(detection["longitude"], detection["latitude"])
        inside[detection["detection_hash"]] = perimeter_geometry.covers(Point(x, y))

    print(f"matched perimeter: {args.fire_name} {args.fire_year} ({perimeter['global_id']})")
    print(f"detections: {len(detections)}; inside final perimeter: {sum(inside.values())}; outside: {len(detections) - sum(inside.values())}")
    detections_by_hash = {d["detection_hash"]: d for d in detections}
    print("method,distance_m,window_hours,groups,singletons,largest_group_share,max_group_diameter_m,max_group_time_span_hours,groups_with_in_perimeter_detection,in_perimeter_detections_in_multimember_groups")
    for distance in distances:
        for hours in windows:
            for method, cluster_fn in (
                ("connected_components", cluster_detections),
                ("bounded_diameter", cluster_detections_bounded),
            ):
                candidates = cluster_fn(
                    detections,
                    max_distance_m=distance,
                    max_time_delta=timedelta(hours=hours),
                )
                singletons, largest_share, max_diameter, max_span, groups_overlapping, interior_grouped = _summarize(
                    candidates, inside, detections_by_hash,
                )
                print(
                    f"{method},{distance:g},{hours:g},{len(candidates)},{singletons},"
                    f"{largest_share:.4f},{max_diameter:.1f},{max_span:.2f},"
                    f"{groups_overlapping},{interior_grouped}"
                )
    print("Interpretation: outputs are provisional candidate incidents; perimeter overlap is spatial only, not incident identity or fire-cause validation. The bounded method uses deterministic greedy assignment and can be order-sensitive.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

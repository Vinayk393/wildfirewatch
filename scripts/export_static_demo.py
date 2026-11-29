"""Export a completed clustering run to a compact, API-independent map bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "web-preview" / "candidate-run.json"
SIMPLIFY_TOLERANCE_DEGREES = 0.0005
COORDINATE_DECIMALS = 4


class ExportError(Exception):
    """Safe-to-display static export failure."""


def get_json(api_url: str, path: str) -> object:
    try:
        with urlopen(f"{api_url.rstrip('/')}{path}", timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ExportError(f"Local API returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError, json.JSONDecodeError):
        raise ExportError("Could not read the local API response.") from None


def read_pages(api_url: str, endpoint: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for offset in range(0, 100_000, 500):
        page = get_json(api_url, f"{endpoint}?limit=500&offset={offset}")
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise ExportError("The local API returned an invalid list response.")
        records.extend(page)
        if len(page) < 500:
            return records
    raise ExportError("The local API exceeded the export pagination limit.")


def point_distance(point: tuple[float, float], start: tuple[float, float], end: tuple[float, float]) -> float:
    latitude = math.radians((start[1] + end[1]) / 2)
    px, py = point[0] * math.cos(latitude), point[1]
    ax, ay = start[0] * math.cos(latitude), start[1]
    bx, by = end[0] * math.cos(latitude), end[1]
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    fraction = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + fraction * dx), py - (ay + fraction * dy))


def simplify_ring(raw_ring: list[list[float]]) -> list[list[float]]:
    points = [(float(point[0]), float(point[1])) for point in raw_ring]
    if points and points[0] != points[-1]:
        points.append(points[0])

    def rdp(ring: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if len(ring) <= 2:
            return ring
        index, distance = max(
            ((i, point_distance(ring[i], ring[0], ring[-1])) for i in range(1, len(ring) - 1)),
            key=lambda entry: entry[1],
        )
        if distance <= SIMPLIFY_TOLERANCE_DEGREES:
            return [ring[0], ring[-1]]
        left = rdp(ring[: index + 1])
        right = rdp(ring[index:])
        return left[:-1] + right

    simplified = rdp(points)
    result = [[round(lon, COORDINATE_DECIMALS), round(lat, COORDINATE_DECIMALS)] for lon, lat in simplified]
    if result and result[0] != result[-1]:
        result.append(result[0])
    return result


def simplify_coordinates(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        return value
    if value and isinstance(value[0], (list, tuple)) and len(value[0]) >= 2 and all(
        isinstance(number, (int, float)) for number in value[0][:2]
    ):
        return simplify_ring(value)
    return [simplify_coordinates(item) for item in value]


def make_export(api_url: str, run_id: str) -> dict[str, object]:
    path_id = quote(run_id, safe="")
    result = get_json(api_url, f"/clustering/runs/{path_id}")
    if not isinstance(result, dict) or result.get("job", {}).get("status") != "succeeded":
        raise ExportError("The requested clustering run is not complete.")
    run = result.get("run")
    groups = result.get("candidate_groups")
    if not isinstance(run, dict) or not isinstance(groups, list):
        raise ExportError("The completed run response is missing its summary or groups.")

    detections = read_pages(api_url, "/detections")
    perimeters = read_pages(api_url, "/perimeters")
    if len(detections) != run.get("detection_count"):
        raise ExportError("The detection count does not match the saved run.")

    group_by_hash = {
        detection_hash: index + 1
        for index, group in enumerate(groups)
        for detection_hash in group.get("detection_hashes", [])
    }
    display_points = []
    for item in detections:
        geometry = item.get("geometry") or {}
        coordinates = geometry.get("coordinates") or [item.get("longitude"), item.get("latitude")]
        if len(coordinates) < 2 or coordinates[0] is None or coordinates[1] is None:
            continue
        display_points.append({
            "lon": round(float(coordinates[0]), COORDINATE_DECIMALS),
            "lat": round(float(coordinates[1]), COORDINATE_DECIMALS),
            "group": group_by_hash.get(item["detection_hash"]),
        })
    if len(display_points) != run.get("detection_count"):
        raise ExportError("The static export contains an unexpected number of detections.")

    perimeter_exports = []
    for item in perimeters:
        geometry = item.get("geometry")
        if not isinstance(geometry, dict) or not geometry.get("coordinates"):
            continue
        perimeter_exports.append({
            "name": item.get("fire_name") or "Unnamed perimeter",
            "year": item.get("fire_year"),
            "acres": round(float(item["gis_acres"]), 1) if item.get("gis_acres") is not None else None,
            "geometry": {
                "type": geometry["type"],
                "coordinates": simplify_coordinates(geometry["coordinates"]),
            },
        })

    acquired = [
        datetime.fromisoformat(str(item["acquired_at"]).replace("Z", "+00:00"))
        for item in detections if item.get("acquired_at")
    ]
    group_detection_count = len(group_by_hash)
    return {
        "schema_version": 1,
        "source_run_id": run_id,
        "exported_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "coordinate_precision_decimal_degrees": COORDINATE_DECIMALS,
        "perimeter_simplification_tolerance_degrees": SIMPLIFY_TOLERANCE_DEGREES,
        "curation": "Display coordinates and simplified perimeter outlines only; detection hashes, per-pixel timestamps, and raw source fields are omitted.",
        "run": {
            "method": run["method"],
            "max_distance_m": run["max_distance_m"],
            "max_time_delta_seconds": run["max_time_delta_seconds"],
            "algorithm_version": run["algorithm_version"],
            "created_at": run["created_at"],
            "detection_count": run["detection_count"],
            "group_count": run["group_count"],
            "singleton_count": run["singleton_count"],
            "ungrouped_count": run["detection_count"] - group_detection_count,
            "first_acquired_at": min(acquired).isoformat().replace("+00:00", "Z") if acquired else None,
            "last_acquired_at": max(acquired).isoformat().replace("+00:00", "Z") if acquired else None,
        },
        "groups": [
            {"id": index + 1, "detection_count": group["detection_count"]}
            for index, group in enumerate(groups)
        ],
        "detections": display_points,
        "perimeters": perimeter_exports,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True, help="completed clustering job/run UUID")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="local FastAPI base URL")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="static JSON destination")
    args = parser.parse_args(argv)
    try:
        export = make_export(args.api_url, args.run_id)
        payload = (json.dumps(export, separators=(",", ":")) + "\n").encode("utf-8")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(payload)
        print(f"Exported {export['run']['detection_count']} detections, {export['run']['group_count']} groups, and {len(export['perimeters'])} perimeters.")
        print(f"Wrote {args.output} ({len(payload)} bytes, SHA-256 {hashlib.sha256(payload).hexdigest()}).")
        return 0
    except (ExportError, KeyError, TypeError, ValueError, OSError) as exc:
        print(str(exc) if isinstance(exc, ExportError) else "Could not create the curated static export.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

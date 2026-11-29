"""Strict parsers and an idempotent local PostGIS importer."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb
from shapely.geometry import LinearRing, MultiPolygon, Polygon, mapping
from shapely.validation import explain_validity

from wildfirewatch.database import create_schema


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIRMS = PROJECT_ROOT / "data/raw/firms/firms_viirs_noaa20_nrt_2026-11-27_2026-11-29.csv"
DEFAULT_CALFIRE = PROJECT_ROOT / "data/raw/calfire/calfire_fire_perimeters_varied_sample_2026-11-29.json"
FIRMS_NUMERIC_FIELDS = {
    "latitude", "longitude", "bright_ti4", "scan", "track", "bright_ti5", "frp"
}
FIRMS_REQUIRED_FIELDS = {"latitude", "longitude", "acq_date", "acq_time"}


class ImportValidationError(ValueError):
    """Raised for malformed or unsupported source records."""


@dataclass(frozen=True)
class ImportSummary:
    detections_inserted: int
    detections_skipped_as_duplicates: int
    perimeter_records_upserted: int


def parse_acquisition_datetime(acq_date: str, acq_time: str) -> datetime:
    """Parse FIRMS YYYY-MM-DD and HHMM (possibly unpadded) as UTC."""
    date_text = str(acq_date).strip()
    time_text = str(acq_time).strip()
    if not re.fullmatch(r"\d{1,4}", time_text):
        raise ImportValidationError("acq_time must contain one to four digits in HHMM form")
    try:
        day = date.fromisoformat(date_text)
        padded = time_text.zfill(4)
        parsed_time = time(int(padded[:2]), int(padded[2:]))
    except (TypeError, ValueError):
        raise ImportValidationError("invalid FIRMS acquisition date or time") from None
    return datetime.combine(day, parsed_time, tzinfo=timezone.utc)


def _decimal_value(value: Any, field: str, *, required: bool = False) -> Decimal | None:
    if value is None or str(value).strip() == "":
        if required:
            raise ImportValidationError(f"required numeric field {field} is empty")
        return None
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ImportValidationError(f"field {field} is not numeric") from None
    if not parsed.is_finite():
        raise ImportValidationError(f"field {field} must be finite")
    return parsed


def _canonical_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = value.normalize()
    return "0" if normalized == 0 else format(normalized, "f")


def parse_firms_csv_text(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    try:
        headers = reader.fieldnames
        rows = list(reader)
    except csv.Error:
        raise ImportValidationError("FIRMS CSV contains malformed quoting or delimiters") from None
    if not headers or len(headers) != len(set(headers)):
        raise ImportValidationError("FIRMS CSV has missing or duplicate column names")
    missing_headers = FIRMS_REQUIRED_FIELDS - set(headers)
    if missing_headers:
        raise ImportValidationError("FIRMS CSV is missing required columns")

    observations: list[dict[str, Any]] = []
    for line_number, row in enumerate(rows, start=2):
        if None in row:
            raise ImportValidationError(f"FIRMS row {line_number} has more values than headers")
        raw = dict(row)
        if any(value is None for value in raw.values()):
            raise ImportValidationError(f"FIRMS row {line_number} has fewer values than headers")
        if all(value is None or value.strip() == "" for value in raw.values()):
            continue
        try:
            acquired_at = parse_acquisition_datetime(raw.get("acq_date") or "", raw.get("acq_time") or "")
            numeric = {
                name: _decimal_value(raw.get(name), name, required=name in {"latitude", "longitude"})
                for name in FIRMS_NUMERIC_FIELDS
            }
            latitude = numeric["latitude"]
            longitude = numeric["longitude"]
            assert latitude is not None and longitude is not None
            if not Decimal(-90) <= latitude <= Decimal(90):
                raise ImportValidationError("latitude is outside [-90, 90]")
            if not Decimal(-180) <= longitude <= Decimal(180):
                raise ImportValidationError("longitude is outside [-180, 180]")
            padded_time = acquired_at.strftime("%H%M")

            normalized_properties: dict[str, Any] = {}
            for name, value in raw.items():
                if name in FIRMS_NUMERIC_FIELDS:
                    normalized_properties[name] = _canonical_decimal(numeric[name])
                elif name == "acq_date":
                    normalized_properties[name] = acquired_at.date().isoformat()
                elif name == "acq_time":
                    normalized_properties[name] = padded_time
                else:
                    normalized_properties[name] = value.strip() if value is not None else None
            normalized_observation = {
                "properties": normalized_properties,
                "acquired_at_utc": acquired_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
            }
            canonical = json.dumps(
                normalized_observation, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            digest = hashlib.sha256(canonical).hexdigest()
            observations.append({
                "detection_hash": digest,
                "acquired_at": acquired_at,
                "acq_date": acquired_at.date(),
                "acq_time_hhmm": padded_time,
                "latitude": float(latitude),
                "longitude": float(longitude),
                "bright_ti4": _float_from_decimal(numeric["bright_ti4"]),
                "scan": _float_from_decimal(numeric["scan"]),
                "track": _float_from_decimal(numeric["track"]),
                "satellite": _text_or_none(raw.get("satellite")),
                "instrument": _text_or_none(raw.get("instrument")),
                "confidence": _text_or_none(raw.get("confidence")),
                "version": _text_or_none(raw.get("version")),
                "bright_ti5": _float_from_decimal(numeric["bright_ti5"]),
                "frp": _float_from_decimal(numeric["frp"]),
                "daynight": _text_or_none(raw.get("daynight")),
                "raw_properties": raw,
            })
        except ImportValidationError as exc:
            raise ImportValidationError(f"FIRMS row {line_number}: {exc}") from None
    return observations


def _float_from_decimal(value: Decimal | None) -> float | None:
    if value is None:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ImportValidationError("numeric value is outside the supported floating-point range")
    return result


def _text_or_none(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip()


def parse_firms_csv(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        raise ImportValidationError("could not read FIRMS CSV input") from None
    records = parse_firms_csv_text(text)
    for record in records:
        record["source_file"] = path.name
    return records


def _parse_epoch_date(value: Any, field: str) -> date | None:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc).date()
        text = str(value).strip()
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            timestamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            return timestamp.astimezone(timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        raise ImportValidationError(f"CAL FIRE field {field} has an invalid date") from None


def _parse_optional_int(value: Any, field: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ImportValidationError(f"CAL FIRE field {field} is not an integer")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        if isinstance(value, str) and not re.fullmatch(r"[+-]?\d+", value.strip()):
            raise ValueError
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ImportValidationError(f"CAL FIRE field {field} is not an integer") from None


def _parse_optional_float(value: Any, field: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ImportValidationError(f"CAL FIRE field {field} is not numeric") from None
    if not math.isfinite(result):
        raise ImportValidationError(f"CAL FIRE field {field} must be finite")
    return result


def _arcgis_polygon_to_geojson(geometry: dict[str, Any]) -> dict[str, Any]:
    rings = geometry.get("rings")
    if not isinstance(rings, list) or not rings:
        raise ImportValidationError("CAL FIRE polygon has no rings")

    shells: list[tuple[list[list[float]], Polygon]] = []
    holes: list[tuple[list[list[float]], Polygon]] = []
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 4:
            raise ImportValidationError("CAL FIRE polygon ring has fewer than four coordinates")
        coordinates: list[list[float]] = []
        for pair in ring:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                raise ImportValidationError("CAL FIRE polygon has an invalid coordinate")
            try:
                x, y = float(pair[0]), float(pair[1])
            except (TypeError, ValueError, OverflowError):
                raise ImportValidationError("CAL FIRE polygon has a non-numeric coordinate") from None
            if not math.isfinite(x) or not math.isfinite(y):
                raise ImportValidationError("CAL FIRE polygon has a non-finite coordinate")
            coordinates.append([x, y])
        if coordinates[0] != coordinates[-1]:
            raise ImportValidationError("CAL FIRE polygon ring is not closed")
        linear_ring = LinearRing(coordinates)
        polygon = Polygon(coordinates)
        if polygon.is_empty or polygon.area == 0 or not polygon.is_valid:
            raise ImportValidationError("CAL FIRE polygon ring is invalid")
        (holes if linear_ring.is_ccw else shells).append((coordinates, polygon))

    assigned_holes: dict[int, list[list[list[float]]]] = {i: [] for i in range(len(shells))}
    for ring, hole_polygon in holes:
        containers = [
            (shell.area, index)
            for index, (_, shell) in enumerate(shells)
            if shell.covers(hole_polygon)
        ]
        if not containers:
            raise ImportValidationError("CAL FIRE polygon contains a hole with no exterior ring")
        assigned_holes[min(containers)[1]].append(ring)

    polygons = [Polygon(ring, assigned_holes[index]) for index, (ring, _) in enumerate(shells)]
    if not polygons:
        raise ImportValidationError("CAL FIRE polygon has no exterior ring")
    result = MultiPolygon(polygons)
    if result.is_empty or not result.is_valid:
        raise ImportValidationError(f"CAL FIRE perimeter geometry is invalid: {explain_validity(result)}")
    return mapping(result)


def parse_calfire_json_text(text: str) -> list[dict[str, Any]]:
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        raise ImportValidationError("CAL FIRE input is not valid JSON") from None
    if not isinstance(document, dict) or "error" in document:
        raise ImportValidationError("CAL FIRE response is not a feature set")
    spatial_reference = document.get("spatialReference") or {}
    wkid = spatial_reference.get("wkid")
    latest_wkid = spatial_reference.get("latestWkid")
    if not (
        wkid in (102100, 3857) and latest_wkid in (None, 102100, 3857)
    ) and not (wkid == 102100 and latest_wkid == 3857):
        raise ImportValidationError("CAL FIRE geometry CRS is not the audited 102100/3857 Web Mercator CRS")
    if document.get("geometryType") != "esriGeometryPolygon":
        raise ImportValidationError("CAL FIRE response geometry type is not polygon")
    features = document.get("features")
    if not isinstance(features, list):
        raise ImportValidationError("CAL FIRE response has no feature list")

    records: list[dict[str, Any]] = []
    seen_ids: set[UUID] = set()
    for index, feature in enumerate(features, start=1):
        if not isinstance(feature, dict) or not isinstance(feature.get("attributes"), dict):
            raise ImportValidationError(f"CAL FIRE feature {index} has malformed attributes")
        attrs = feature["attributes"]
        global_value = attrs.get("GlobalID")
        try:
            global_id = UUID(str(global_value).strip("{}"))
        except (TypeError, ValueError, AttributeError):
            raise ImportValidationError(f"CAL FIRE feature {index} has an invalid GlobalID") from None
        if global_id in seen_ids:
            raise ImportValidationError(f"CAL FIRE feature {index} repeats a GlobalID")
        seen_ids.add(global_id)
        objectid = _parse_optional_int(attrs.get("OBJECTID"), "OBJECTID")
        if objectid is None:
            raise ImportValidationError(f"CAL FIRE feature {index} has no OBJECTID")
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            raise ImportValidationError(f"CAL FIRE feature {index} has no polygon geometry")
        geojson = _arcgis_polygon_to_geojson(geometry)
        records.append({
            "global_id": global_id,
            "objectid": objectid,
            "fire_year": _parse_optional_int(attrs.get("YEAR_"), "YEAR_"),
            "state": _text_or_none(attrs.get("STATE")),
            "agency": _text_or_none(attrs.get("AGENCY")),
            "unit_id": _text_or_none(attrs.get("UNIT_ID")),
            "fire_name": _text_or_none(attrs.get("FIRE_NAME")),
            "incident_num": _text_or_none(attrs.get("INC_NUM")),
            "irwin_id": _text_or_none(attrs.get("IRWINID")),
            "alarm_date": _parse_epoch_date(attrs.get("ALARM_DATE"), "ALARM_DATE"),
            "containment_date": _parse_epoch_date(attrs.get("CONT_DATE"), "CONT_DATE"),
            "cause": _parse_optional_int(attrs.get("CAUSE"), "CAUSE"),
            "collection_method": _parse_optional_int(attrs.get("C_METHOD"), "C_METHOD"),
            "objective": _parse_optional_int(attrs.get("OBJECTIVE"), "OBJECTIVE"),
            "gis_acres": _parse_optional_float(attrs.get("GIS_ACRES"), "GIS_ACRES"),
            "comments": _text_or_none(attrs.get("COMMENTS")),
            "complex_name": _text_or_none(attrs.get("COMPLEX_NAME")),
            "complex_id": _text_or_none(attrs.get("COMPLEX_ID")),
            "fire_num": _text_or_none(attrs.get("FIRE_NUM")),
            "decades": _text_or_none(attrs.get("DECADES")),
            "shape_area": _parse_optional_float(attrs.get("Shape__Area"), "Shape__Area"),
            "shape_length": _parse_optional_float(attrs.get("Shape__Length"), "Shape__Length"),
            "raw_properties": attrs,
            "geometry_geojson": geojson,
        })
    return records


def parse_calfire_json(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ImportValidationError("could not read CAL FIRE JSON input") from None
    records = parse_calfire_json_text(text)
    for record in records:
        record["source_file"] = path.name
    return records


DETECTION_INSERT = """
INSERT INTO firms_detections (
    detection_hash, acquired_at, acq_date, acq_time_hhmm, latitude, longitude,
    bright_ti4, scan, track, satellite, instrument, confidence, version,
    bright_ti5, frp, daynight, source_file, raw_properties, geom
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
    ST_SetSRID(ST_MakePoint(%s, %s), 4326)
)
ON CONFLICT (detection_hash) DO NOTHING
"""

PERIMETER_UPSERT = """
INSERT INTO calfire_perimeters (
    global_id, objectid, fire_year, state, agency, unit_id, fire_name,
    incident_num, irwin_id, alarm_date, containment_date, cause,
    collection_method, objective, gis_acres, comments, complex_name, complex_id,
    fire_num, decades, shape_area, shape_length, source_file, raw_properties, geom
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 3857))
)
ON CONFLICT (global_id) DO UPDATE SET
    objectid = EXCLUDED.objectid,
    fire_year = EXCLUDED.fire_year,
    state = EXCLUDED.state,
    agency = EXCLUDED.agency,
    unit_id = EXCLUDED.unit_id,
    fire_name = EXCLUDED.fire_name,
    incident_num = EXCLUDED.incident_num,
    irwin_id = EXCLUDED.irwin_id,
    alarm_date = EXCLUDED.alarm_date,
    containment_date = EXCLUDED.containment_date,
    cause = EXCLUDED.cause,
    collection_method = EXCLUDED.collection_method,
    objective = EXCLUDED.objective,
    gis_acres = EXCLUDED.gis_acres,
    comments = EXCLUDED.comments,
    complex_name = EXCLUDED.complex_name,
    complex_id = EXCLUDED.complex_id,
    fire_num = EXCLUDED.fire_num,
    decades = EXCLUDED.decades,
    shape_area = EXCLUDED.shape_area,
    shape_length = EXCLUDED.shape_length,
    source_file = EXCLUDED.source_file,
    raw_properties = EXCLUDED.raw_properties,
    geom = EXCLUDED.geom,
    imported_at = now()
"""


def load_records(connection: Any, detections: list[dict[str, Any]], perimeters: list[dict[str, Any]]) -> ImportSummary:
    create_schema(connection)
    inserted_detections = 0
    for record in detections:
        cursor = connection.execute(DETECTION_INSERT, (
            record["detection_hash"], record["acquired_at"], record["acq_date"],
            record["acq_time_hhmm"], record["latitude"], record["longitude"],
            record["bright_ti4"], record["scan"], record["track"],
            record["satellite"], record["instrument"], record["confidence"],
            record["version"], record["bright_ti5"], record["frp"], record["daynight"],
            record["source_file"], Jsonb(record["raw_properties"]),
            record["longitude"], record["latitude"],
        ))
        inserted_detections += max(cursor.rowcount, 0)

    for record in perimeters:
        connection.execute(PERIMETER_UPSERT, (
            record["global_id"], record["objectid"], record["fire_year"],
            record["state"], record["agency"], record["unit_id"], record["fire_name"],
            record["incident_num"], record["irwin_id"], record["alarm_date"],
            record["containment_date"], record["cause"], record["collection_method"],
            record["objective"], record["gis_acres"], record["comments"],
            record["complex_name"], record["complex_id"], record["fire_num"],
            record["decades"], record["shape_area"], record["shape_length"],
            record["source_file"], Jsonb(record["raw_properties"]),
            json.dumps(record["geometry_geojson"], separators=(",", ":")),
        ))
    return ImportSummary(
        detections_inserted=inserted_detections,
        detections_skipped_as_duplicates=len(detections) - inserted_detections,
        perimeter_records_upserted=len(perimeters),
    )


def import_sources(
    firms_path: Path,
    calfire_path: Path,
    database_url: str,
    *,
    connect_factory: Callable[..., Any] = psycopg.connect,
) -> ImportSummary:
    # Validate both complete files before opening the transaction to avoid partial imports.
    detections = parse_firms_csv(firms_path)
    perimeters = parse_calfire_json(calfire_path)
    with connect_factory(database_url) as connection:
        return load_records(connection, detections, perimeters)


def main(argv: list[str] | None = None) -> int:
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description="Import the audited local samples into PostGIS")
    parser.add_argument("--firms", type=Path, default=DEFAULT_FIRMS)
    parser.add_argument("--calfire", type=Path, default=DEFAULT_CALFIRE)
    args = parser.parse_args(argv)
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is not set; start the Compose services and run this inside the API container.", file=sys.stderr)
        return 2
    try:
        summary = import_sources(args.firms, args.calfire, database_url)
    except ImportValidationError as exc:
        print(f"Import rejected: {exc}", file=sys.stderr)
        return 2
    except psycopg.Error:
        # Database exceptions may contain connection details, so only print a safe summary.
        print("Database import failed; the transaction was rolled back.", file=sys.stderr)
        return 1
    print(f"FIRMS rows inserted: {summary.detections_inserted}")
    print(f"FIRMS rows skipped as duplicates: {summary.detections_skipped_as_duplicates}")
    print(f"CAL FIRE perimeter records upserted: {summary.perimeter_records_upserted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

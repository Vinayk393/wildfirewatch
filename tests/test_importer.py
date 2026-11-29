from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from wildfirewatch.importer import (
    DETECTION_INSERT,
    PERIMETER_UPSERT,
    ImportValidationError,
    import_sources,
    parse_acquisition_datetime,
    parse_calfire_json_text,
    parse_firms_csv_text,
)


FIRMS_HEADER = (
    "latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,"
    "instrument,confidence,version,bright_ti5,frp,daynight\n"
)
FIRMS_ROW = "34.1,-117.2,300.25,0.5,0.6,2026-11-28,938,N20,VIIRS,n,2.0NRT,290.4,1.25,D\n"


def perimeter_document(*, rings: list[list[list[float]]] | None = None) -> str:
    ring = rings or [[
        [0, 0], [0, 10], [10, 10], [10, 0], [0, 0]
    ]]
    return json.dumps({
        "geometryType": "esriGeometryPolygon",
        "spatialReference": {"wkid": 102100, "latestWkid": 3857},
        "fields": [],
        "features": [{
            "attributes": {
                "OBJECTID": 42,
                "GlobalID": "b034497d-9e0c-419c-b3e8-9d414845eb97",
                "YEAR_": 2025,
                "GIS_ACRES": 12.5,
                "IRWINID": None,
            },
            "geometry": {"rings": ring},
        }],
    })


def test_unpadded_firms_time_is_parsed_as_utc() -> None:
    result = parse_acquisition_datetime("2026-11-28", "938")
    assert result == datetime(2026, 11, 28, 9, 38, tzinfo=timezone.utc)


@pytest.mark.parametrize("value", ["2461", "2400", "-1", "9:38", "12345", ""])
def test_invalid_firms_time_is_rejected(value: str) -> None:
    with pytest.raises(ImportValidationError):
        parse_acquisition_datetime("2026-11-28", value)


def test_firms_normalized_hash_ignores_unpadded_time_format() -> None:
    first = parse_firms_csv_text(FIRMS_HEADER + FIRMS_ROW)[0]
    second = parse_firms_csv_text(FIRMS_HEADER + FIRMS_ROW.replace(",938,", ",0938,"))[0]
    assert first["acquired_at"] == second["acquired_at"]
    assert first["detection_hash"] == second["detection_hash"]
    assert first["raw_properties"]["acq_time"] == "938"


def test_malformed_firms_row_is_rejected() -> None:
    malformed = FIRMS_HEADER + FIRMS_ROW.replace("34.1", "not-a-latitude")
    with pytest.raises(ImportValidationError, match="row 2"):
        parse_firms_csv_text(malformed)


def test_calfire_alias_crs_is_stored_as_3857_and_geometry_is_multipolygon() -> None:
    record = parse_calfire_json_text(perimeter_document())[0]
    geometry = record["geometry_geojson"]
    assert geometry["type"] == "MultiPolygon"
    assert geometry["coordinates"][0][0][0] == (0.0, 0.0)
    assert record["global_id"] == UUID("b034497d-9e0c-419c-b3e8-9d414845eb97")


def test_malformed_calfire_self_intersection_is_rejected() -> None:
    bow_tie = [[0, 0], [10, 10], [0, 10], [10, 0], [0, 0]]
    with pytest.raises(ImportValidationError, match="ring is invalid"):
        parse_calfire_json_text(perimeter_document(rings=[bow_tie]))


class FakeCursor:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount

    def fetchall(self) -> list[dict[str, Any]]:
        return []


class FakeConnection:
    """Minimal persistent store to exercise the importer's conflict keys."""

    def __init__(self) -> None:
        self.detections: dict[str, tuple[Any, ...]] = {}
        self.perimeters: dict[UUID, tuple[Any, ...]] = {}

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def execute(self, statement: str, params: tuple[Any, ...] | None = None) -> FakeCursor:
        if "INSERT INTO firms_detections" in statement:
            assert "ON CONFLICT (detection_hash) DO NOTHING" in statement
            key = str(params[0])
            if key in self.detections:
                return FakeCursor(0)
            self.detections[key] = params
            return FakeCursor(1)
        if "INSERT INTO calfire_perimeters" in statement:
            assert "ON CONFLICT (global_id) DO UPDATE" in statement
            self.perimeters[params[0]] = params
            return FakeCursor(1)
        return FakeCursor(-1)


def test_rerunning_importer_does_not_duplicate_records(tmp_path: Path) -> None:
    firms_path = tmp_path / "firms.csv"
    firms_path.write_text(FIRMS_HEADER + FIRMS_ROW, encoding="utf-8")
    calfire_path = tmp_path / "calfire.json"
    calfire_path.write_text(perimeter_document(), encoding="utf-8")
    database = FakeConnection()

    def connect_factory(_: str) -> FakeConnection:
        return database

    first = import_sources(firms_path, calfire_path, "unused-test-dsn", connect_factory=connect_factory)
    second = import_sources(firms_path, calfire_path, "unused-test-dsn", connect_factory=connect_factory)

    assert first.detections_inserted == 1
    assert second.detections_inserted == 0
    assert second.detections_skipped_as_duplicates == 1
    assert len(database.detections) == 1
    assert len(database.perimeters) == 1
    assert first.perimeter_records_upserted == second.perimeter_records_upserted == 1
    assert "ON CONFLICT (detection_hash) DO NOTHING" in DETECTION_INSERT
    assert "ON CONFLICT (global_id) DO UPDATE" in PERIMETER_UPSERT

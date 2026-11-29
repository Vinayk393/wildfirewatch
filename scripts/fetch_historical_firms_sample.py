"""Fetch a bounded historical FIRMS sample with a key-free manifest."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

from scripts.fetch_firms_sample import (
    API_ROOT,
    OUTPUT_DIR,
    FetchError,
    count_rows,
    fetch_bytes,
    sample_summary,
    write_atomically,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_START = date(2025, 1, 22)
DEFAULT_DAYS = 5
DEFAULT_PRODUCT = "VIIRS_NOAA20_SP"
DEFAULT_BBOX = "-118.7168,34.4012,-118.4503,34.6554"
HUGHES_GLOBAL_ID = "b034497d-9e0c-419c-b3e8-9d414845eb97"


def parse_bbox(value: str) -> tuple[float, float, float, float]:
    try:
        parts = tuple(float(part.strip()) for part in value.split(","))
    except (TypeError, ValueError):
        raise FetchError("Bounding box must be west,south,east,north in EPSG:4326.") from None
    if len(parts) != 4:
        raise FetchError("Bounding box must be west,south,east,north in EPSG:4326.")
    west, south, east, north = parts
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise FetchError("Bounding box coordinates are outside EPSG:4326 limits.")
    return west, south, east, north


def get_availability(api_key: str, product: str) -> tuple[date, date]:
    safe_key = quote(api_key, safe="")
    url = f"{API_ROOT}/data_availability/csv/{safe_key}/all"
    payload = fetch_bytes(url, accept="text/csv")
    try:
        rows = csv.DictReader(payload.decode("utf-8-sig").splitlines())
        row = next(item for item in rows if item.get("data_id") == product)
        return date.fromisoformat(row["min_date"]), date.fromisoformat(row["max_date"])
    except (UnicodeDecodeError, csv.Error, StopIteration, KeyError, ValueError, TypeError):
        raise FetchError("Could not determine date availability for the selected FIRMS product.") from None


def fetch_area_csv(
    api_key: str,
    product: str,
    bbox: str,
    start_date: date,
    day_count: int,
) -> bytes:
    safe_key = quote(api_key, safe="")
    safe_product = quote(product, safe="")
    safe_bbox = quote(bbox, safe=",")
    url = f"{API_ROOT}/area/csv/{safe_key}/{safe_product}/{safe_bbox}/{day_count}/{start_date.isoformat()}"
    payload = fetch_bytes(url, accept="text/csv")
    try:
        rows = csv.reader(payload.decode("utf-8-sig").splitlines())
        headers = next(rows)
        required = {"latitude", "longitude", "acq_date", "acq_time"}
        if not required.issubset(set(headers)):
            raise FetchError("FIRMS response is missing required observation fields.")
    except (UnicodeDecodeError, csv.Error, StopIteration):
        raise FetchError("FIRMS returned an invalid historical CSV response.") from None
    return payload


def main(argv: list[str] | None = None) -> int:
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description="Fetch a historical FIRMS sample and provenance manifest")
    parser.add_argument("--product", default=DEFAULT_PRODUCT)
    parser.add_argument("--start-date", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, choices=range(1, 6))
    parser.add_argument("--bbox", default=DEFAULT_BBOX, help="west,south,east,north in EPSG:4326")
    parser.add_argument("--fire-name", default="HUGHES")
    parser.add_argument("--fire-year", type=int, default=2025)
    parser.add_argument("--perimeter-global-id", default=HUGHES_GLOBAL_ID)
    args = parser.parse_args(argv)
    api_key = os.environ.get("FIRMS_MAP_KEY", "").strip()
    if not api_key or api_key == "replace-with-your-free-firms-map-key":
        print("FIRMS_MAP_KEY is not set in the local environment.", file=sys.stderr)
        return 2
    try:
        bbox = parse_bbox(args.bbox)
        last_date = args.start_date + timedelta(days=args.days - 1)
        availability_start, availability_end = get_availability(api_key, args.product)
        if args.start_date < availability_start or last_date > availability_end:
            raise FetchError("Requested dates are outside the product's current availability range.")
        payload = fetch_area_csv(api_key, args.product, args.bbox, args.start_date, args.days)
        row_count = count_rows(payload)
        summary = sample_summary(payload)
        fetched_at = datetime.now(timezone.utc)
        slug = re.sub(r"[^a-z0-9]+", "_", args.fire_name.lower()).strip("_") or "perimeter"
        date_list = [(args.start_date + timedelta(days=day)).isoformat() for day in range(args.days)]
        stem = f"firms_{args.product.lower()}_{slug}_{args.start_date.isoformat()}_{last_date.isoformat()}"
        csv_path = OUTPUT_DIR / f"{stem}.csv"
        manifest_path = OUTPUT_DIR / f"{stem}.manifest.json"
        checksum = hashlib.sha256(payload).hexdigest()

        write_atomically(csv_path, payload)
        manifest = {
            "fetched_at_utc": fetched_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "source": "NASA FIRMS Area API",
            "product": args.product,
            "bounding_box_west_south_east_north": list(bbox),
            "requested_dates_utc": date_list,
            "availability_range_utc": [availability_start.isoformat(), availability_end.isoformat()],
            "row_count": row_count,
            "file": csv_path.name,
            "sha256": checksum,
            "matched_perimeter": {
                "source": "CAL FIRE FRAP Historical Fire Perimeters",
                "fire_name": args.fire_name,
                "fire_year": args.fire_year,
                "global_id": args.perimeter_global_id,
            },
        }
        write_atomically(manifest_path, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        print(f"Saved {row_count} FIRMS rows to {csv_path.relative_to(PROJECT_ROOT)}.")
        print(f"Manifest: {manifest_path.relative_to(PROJECT_ROOT)}")
        print("Sample audit:")
        print(json.dumps(summary, indent=2))
        return 0
    except FetchError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

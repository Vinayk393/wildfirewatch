"""Fetch a small, untouched NASA FIRMS VIIRS CSV sample and manifest."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import ssl
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import certifi
from dotenv import load_dotenv


PRODUCT = "VIIRS_NOAA20_NRT"
BOUNDING_BOX = "-125,32,-114,42"
DAY_COUNT = 3
API_ROOT = "https://firms.modaps.eosdis.nasa.gov/api"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "data" / "raw" / "firms"


class FetchError(Exception):
    """Safe-to-display error that never includes a request URL or key."""


def fetch_bytes(url: str, *, accept: str) -> bytes:
    request = Request(url, headers={"Accept": accept, "User-Agent": "WildfireWatch-local-sample/0.1"})
    try:
        tls_context = ssl.create_default_context(cafile=certifi.where())
        with urlopen(request, timeout=45, context=tls_context) as response:
            return response.read()
    except HTTPError as exc:
        # Do not stringify HTTPError: its representation can include the URL.
        raise FetchError(f"FIRMS returned HTTP {exc.code}.") from None
    except URLError:
        raise FetchError("Could not connect to the FIRMS service.") from None
    except TimeoutError:
        raise FetchError("The FIRMS request timed out.") from None
    except OSError:
        raise FetchError("Could not read the FIRMS response.") from None


def get_available_end_date(api_key: str) -> date:
    url = f"{API_ROOT}/data_availability/csv/{api_key}/all"
    payload = fetch_bytes(url, accept="text/csv")
    try:
        rows = csv.DictReader(payload.decode("utf-8-sig").splitlines())
        product_row = next(row for row in rows if row.get("data_id") == PRODUCT)
        return date.fromisoformat(product_row["max_date"])
    except (UnicodeDecodeError, csv.Error, StopIteration, KeyError, ValueError, TypeError):
        raise FetchError("Could not determine the available FIRMS date range for the requested product.") from None


def fetch_csv(api_key: str, start_date: date) -> bytes:
    # FIRMS DATE is the first requested day; DAY_RANGE then extends forward.
    url = f"{API_ROOT}/area/csv/{api_key}/{PRODUCT}/{BOUNDING_BOX}/{DAY_COUNT}/{start_date.isoformat()}"
    payload = fetch_bytes(url, accept="text/csv")
    try:
        text = payload.decode("utf-8-sig")
        rows = csv.reader(text.splitlines())
        header = next(rows)
        if not header or not any(row for row in rows):
            raise FetchError("FIRMS returned a CSV without data rows.")
    except (UnicodeDecodeError, csv.Error, StopIteration):
        raise FetchError("FIRMS returned an invalid CSV response.") from None
    return payload


def count_rows(payload: bytes) -> int:
    try:
        rows = csv.reader(payload.decode("utf-8-sig").splitlines())
        next(rows)
        return sum(1 for row in rows if row)
    except (UnicodeDecodeError, csv.Error, StopIteration):
        raise FetchError("Could not count rows in the FIRMS CSV.") from None


def sample_summary(payload: bytes) -> dict[str, object]:
    try:
        text = payload.decode("utf-8-sig")
        reader = csv.DictReader(text.splitlines())
        columns = reader.fieldnames or []
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error):
        raise FetchError("Could not inspect fields in the FIRMS CSV.") from None

    missing = {
        column: sum(1 for row in rows if (row.get(column) or "").strip().lower() in {"", "null", "none", "na", "n/a"})
        for column in columns
    }
    missing = {column: count for column, count in missing.items() if count}

    coordinate_values: dict[str, list[float]] = {"latitude": [], "longitude": []}
    for row in rows:
        for column in coordinate_values:
            try:
                value = float(row.get(column, ""))
                if math.isfinite(value):
                    coordinate_values[column].append(value)
            except (TypeError, ValueError):
                pass
    coordinate_bounds = {
        column: [min(values), max(values)]
        for column, values in coordinate_values.items()
        if values
    }

    def duplicate_count(keys: list[tuple[str, ...]]) -> int:
        return len(keys) - len(set(keys))

    exact_keys = [tuple(row.get(column, "") or "" for column in columns) for row in rows]
    candidate_columns = [
        name for name in ("latitude", "longitude", "acq_date", "acq_time", "satellite", "instrument")
        if name in columns
    ]
    candidate_keys = [tuple(row.get(column, "") or "" for column in candidate_columns) for row in rows]

    return {
        "columns": columns,
        "missing_values_by_column": missing,
        "coordinate_bounds": coordinate_bounds,
        "timestamp_fields": [name for name in ("acq_date", "acq_time") if name in columns],
        "exact_duplicate_rows": duplicate_count(exact_keys),
        "repeated_candidate_observation_keys": duplicate_count(candidate_keys) if candidate_columns else None,
        "candidate_observation_key_fields": candidate_columns,
    }


def write_atomically(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".firms-", delete=False) as stream:
            temp_name = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except OSError:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)
        raise FetchError("Could not save the FIRMS sample locally.") from None


def main() -> int:
    # Only read the project's ignored .env; preserve any shell-provided value.
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", override=False)
    api_key = os.environ.get("FIRMS_MAP_KEY", "").strip()
    if not api_key or api_key == "replace-with-your-free-firms-map-key":
        print("FIRMS_MAP_KEY is not set in the local environment.", file=sys.stderr)
        return 2

    try:
        end_date = get_available_end_date(api_key)
        start_date = end_date - timedelta(days=DAY_COUNT - 1)
        payload = fetch_csv(api_key, start_date)
        row_count = count_rows(payload)
        summary = sample_summary(payload)
        fetched_at = datetime.now(timezone.utc)
        stem = f"firms_{PRODUCT.lower()}_{start_date.isoformat()}_{end_date.isoformat()}"
        csv_path = OUTPUT_DIR / f"{stem}.csv"
        manifest_path = OUTPUT_DIR / f"{stem}.manifest.json"
        checksum = hashlib.sha256(payload).hexdigest()

        write_atomically(csv_path, payload)
        manifest = {
            "fetched_at_utc": fetched_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "product": PRODUCT,
            "bounding_box_west_south_east_north": [-125, 32, -114, 42],
            "requested_dates_utc": [
                (start_date + timedelta(days=offset)).isoformat()
                for offset in range(DAY_COUNT)
            ],
            "row_count": row_count,
            "file": csv_path.name,
            "sha256": checksum,
        }
        write_atomically(manifest_path, (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
        print(f"Saved {row_count} FIRMS rows to {csv_path.relative_to(Path(__file__).resolve().parents[1])}.")
        print(f"Manifest: {manifest_path.relative_to(Path(__file__).resolve().parents[1])}")
        print("Sample audit:")
        print(json.dumps(summary, indent=2))
        return 0
    except FetchError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

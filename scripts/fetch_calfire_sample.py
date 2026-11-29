"""Fetch the small, varied CAL FIRE perimeter sample used in local demos.

The selected OBJECTIDs reproduce the audited sample selection, but ArcGIS row
IDs and feature attributes can change between service releases. The response
body is saved byte-for-byte; it is never transformed by this script.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PROJECT_ROOT / "data" / "raw" / "calfire"
FEATURE_LAYER = "https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/California_Historic_Fire_Perimeters/FeatureServer/0"
OBJECT_IDS = (10, 521, 1074, 3903, 3947, 5497, 7481, 13062)
OUTPUT_NAME = "calfire_fire_perimeters_varied_sample.json"


class FetchError(Exception):
    """Safe-to-display source fetch failure."""


def fetch_response() -> bytes:
    query = (
        "?objectIds=" + ",".join(map(str, OBJECT_IDS))
        + "&outFields=*&returnGeometry=true&outSR=3857&f=json"
    )
    request = Request(
        FEATURE_LAYER + "/query" + query,
        headers={"Accept": "application/json", "User-Agent": "WildfireWatch-local-sample/0.1"},
    )
    try:
        with urlopen(request, timeout=45) as response:
            payload = response.read()
    except HTTPError as exc:
        raise FetchError(f"CAL FIRE returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError):
        raise FetchError("Could not retrieve the CAL FIRE sample.") from None
    try:
        document = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise FetchError("CAL FIRE returned an invalid JSON response.") from None
    if (
        not isinstance(document, dict)
        or document.get("error")
        or not isinstance(document.get("features"), list)
        or len(document["features"]) != len(OBJECT_IDS)
    ):
        raise FetchError("CAL FIRE did not return all selected perimeter records.")
    return payload


def write_atomically(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".calfire-", delete=False) as stream:
            temp_name = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except OSError:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)
        raise FetchError("Could not save the CAL FIRE sample locally.") from None


def main() -> int:
    try:
        payload = fetch_response()
        path = OUTPUT_DIR / OUTPUT_NAME
        digest = hashlib.sha256(payload).hexdigest()
        write_atomically(path, payload)
        manifest = {
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "source": FEATURE_LAYER,
            "selection": {"method": "ArcGIS objectIds query", "object_ids": list(OBJECT_IDS)},
            "row_count": len(json.loads(payload)["features"]),
            "file": path.name,
            "sha256": digest,
        }
        write_atomically(
            OUTPUT_DIR / "calfire_fire_perimeters_varied_sample.manifest.json",
            (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
        )
        print(f"Saved {manifest['row_count']} CAL FIRE perimeter records to {path.relative_to(PROJECT_ROOT)}.")
        print(f"SHA-256: {digest}")
        return 0
    except FetchError as exc:
        print(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

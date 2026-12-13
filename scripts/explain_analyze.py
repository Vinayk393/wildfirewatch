"""Capture real PostGIS EXPLAIN (ANALYZE, BUFFERS) plans before and after indexing across 100k+ rows."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from psycopg.rows import dict_row
from testcontainers.postgres import PostgresContainer


POSTGIS_IMAGE = "postgis/postgis:16-3.4"
ROW_COUNT = 100_000
JOB_COUNT = 10_000

QUERY_ST_DWITHIN = """
EXPLAIN (ANALYZE, BUFFERS)
SELECT detection_hash, acquired_at, latitude, longitude
FROM firms_detections
WHERE ST_DWithin(
    geom::geography,
    ST_SetSRID(ST_MakePoint(-118.50, 34.50), 4326)::geography,
    5000.0
);
"""

QUERY_SPATIOTEMPORAL_WINDOW = """
EXPLAIN (ANALYZE, BUFFERS)
SELECT detection_hash, acquired_at, latitude, longitude
FROM firms_detections
WHERE ST_DWithin(
    geom::geography,
    ST_SetSRID(ST_MakePoint(-118.50, 34.50), 4326)::geography,
    5000.0
)
AND acquired_at >= '2025-01-23T00:00:00Z'::timestamptz
AND acquired_at <= '2025-01-23T06:00:00Z'::timestamptz
ORDER BY acquired_at, detection_hash;
"""

QUERY_WORKER_CLAIM = """
EXPLAIN (ANALYZE, BUFFERS)
SELECT job_id
FROM clustering_jobs
WHERE status = 'queued'
  AND next_attempt_at <= clock_timestamp()
ORDER BY next_attempt_at, created_at, job_id
FOR UPDATE SKIP LOCKED
LIMIT 1;
"""


def _extract_timing_ms(plan_lines: list[str]) -> dict[str, float | None]:
    planning = None
    execution = None
    for line in plan_lines:
        if m := re.search(r"Planning Time:\s+([0-9.]+)\s+ms", line):
            planning = float(m.group(1))
        if m := re.search(r"Execution Time:\s+([0-9.]+)\s+ms", line):
            execution = float(m.group(1))
    return {"planning_ms": planning, "execution_ms": execution}


def _run_explain(conn: psycopg.Connection, sql: str) -> dict[str, object]:
    rows = conn.execute(sql).fetchall()
    lines = [row["QUERY PLAN"] for row in rows]
    timings = _extract_timing_ms(lines)
    return {
        "plan": "\n".join(lines),
        "planning_ms": timings["planning_ms"],
        "execution_ms": timings["execution_ms"],
    }


def _populate_data(conn: psycopg.Connection) -> None:
    # Insert 100,000 spatial points spread across California
    conn.execute(
        f"""
        INSERT INTO firms_detections (
            detection_hash, acquired_at, acq_date, acq_time_hhmm,
            latitude, longitude, source_file, raw_properties, geom
        )
        SELECT
            lpad(to_hex(i), 64, '0'),
            '2025-01-22T00:00:00Z'::timestamptz + ((i % 4320) * interval '1 minute'),
            DATE '2025-01-22' + ((i % 3) * interval '1 day'),
            '1200',
            32.5 + (((i::bigint * 7919) % 10000) / 10000.0) * 9.5,
            -124.4 + (((i::bigint * 104729) % 10000) / 10000.0) * 10.2,
            'synthetic-100k',
            '{{}}'::jsonb,
            ST_SetSRID(
                ST_MakePoint(
                    -124.4 + (((i::bigint * 104729) % 10000) / 10000.0) * 10.2,
                    32.5 + (((i::bigint * 7919) % 10000) / 10000.0) * 9.5
                ),
                4326
            )
        FROM generate_series(1, {ROW_COUNT}) AS s(i);
        """
    )
    # Insert 10,000 jobs (9,950 succeeded, 50 queued)
    conn.execute(
        f"""
        INSERT INTO clustering_jobs (
            job_id, idempotency_key, request_fingerprint, method,
            max_distance_m, max_time_delta_seconds, algorithm_version, status
        )
        SELECT
            gen_random_uuid(),
            'load-key-' || i::text,
            lpad(to_hex(i), 64, 'a'),
            'bounded_diameter',
            1000.0,
            21600.0,
            'candidate-clustering-v1',
            CASE WHEN i <= 9950 THEN 'succeeded' ELSE 'queued' END
        FROM generate_series(1, {JOB_COUNT}) AS s(i);
        """
    )
    conn.commit()


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    alembic_cfg = Config(str(repo_root / "alembic.ini"))

    with PostgresContainer(POSTGIS_IMAGE) as pg:
        url = pg.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
        os.environ["DATABASE_URL"] = url

        # 1. Migrate to 0001 (baseline without geography GiST or partial claim index)
        command.upgrade(alembic_cfg, "0001_initial_schema")

        with psycopg.connect(url, row_factory=dict_row) as conn:
            _populate_data(conn)
            # Add next_attempt_at temporarily for the pre-index claim query comparison, or test pre-0002 state
            conn.execute(
                "ALTER TABLE clustering_jobs ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()"
            )
            conn.commit()
            conn.execute("ANALYZE firms_detections")
            conn.execute("ANALYZE clustering_jobs")
            conn.commit()

            before = {
                "st_dwithin_100k": _run_explain(conn, QUERY_ST_DWITHIN),
                "spatiotemporal_window_100k": _run_explain(conn, QUERY_SPATIOTEMPORAL_WINDOW),
                "worker_claim_skip_locked_10k": _run_explain(conn, QUERY_WORKER_CLAIM),
            }

        # 2. Upgrade to 0002 (adds firms_detections_geog_gix, acquired_at_hash_idx, clustering_jobs_claim_idx)
        command.upgrade(alembic_cfg, "head")

        with psycopg.connect(url, row_factory=dict_row) as conn:
            conn.execute("ANALYZE firms_detections")
            conn.execute("ANALYZE clustering_jobs")
            conn.commit()

            after = {
                "st_dwithin_100k": _run_explain(conn, QUERY_ST_DWITHIN),
                "spatiotemporal_window_100k": _run_explain(conn, QUERY_SPATIOTEMPORAL_WINDOW),
                "worker_claim_skip_locked_10k": _run_explain(conn, QUERY_WORKER_CLAIM),
            }

        report = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "postgis_image": POSTGIS_IMAGE,
            "firms_detections_rows": ROW_COUNT,
            "clustering_jobs_rows": JOB_COUNT,
            "before": before,
            "after": after,
        }

        out_dir = repo_root / "docs" / "benchmarks"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "query-plans.json").write_text(json.dumps(report, indent=2))

        print(json.dumps({
            k: {
                "before_exec_ms": before[k]["execution_ms"],
                "after_exec_ms": after[k]["execution_ms"],
            }
            for k in before
        }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

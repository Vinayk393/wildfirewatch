"""PostGIS schema and database helpers for the local prototype."""

from __future__ import annotations

SCHEMA_STATEMENTS = (
    "CREATE EXTENSION IF NOT EXISTS postgis",
    """
    CREATE TABLE IF NOT EXISTS firms_detections (
        detection_hash CHAR(64) PRIMARY KEY,
        acquired_at TIMESTAMPTZ NOT NULL,
        acq_date DATE NOT NULL,
        acq_time_hhmm CHAR(4) NOT NULL,
        latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
        longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
        bright_ti4 DOUBLE PRECISION,
        scan DOUBLE PRECISION,
        track DOUBLE PRECISION,
        satellite TEXT,
        instrument TEXT,
        confidence TEXT,
        version TEXT,
        bright_ti5 DOUBLE PRECISION,
        frp DOUBLE PRECISION,
        daynight TEXT,
        source_file TEXT NOT NULL,
        raw_properties JSONB NOT NULL,
        geom geometry(Point, 4326) NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS firms_detections_acquired_at_idx ON firms_detections (acquired_at DESC)",
    "CREATE INDEX IF NOT EXISTS firms_detections_acquired_at_hash_idx ON firms_detections (acquired_at, detection_hash)",
    "CREATE INDEX IF NOT EXISTS firms_detections_geom_gix ON firms_detections USING GIST (geom)",
    "CREATE INDEX IF NOT EXISTS firms_detections_geog_gix ON firms_detections USING GIST ((geom::geography))",
    """
    CREATE TABLE IF NOT EXISTS calfire_perimeters (
        global_id UUID PRIMARY KEY,
        objectid BIGINT NOT NULL,
        fire_year SMALLINT,
        state TEXT,
        agency TEXT,
        unit_id TEXT,
        fire_name TEXT,
        incident_num TEXT,
        irwin_id TEXT,
        alarm_date DATE,
        containment_date DATE,
        cause SMALLINT,
        collection_method SMALLINT,
        objective SMALLINT,
        gis_acres DOUBLE PRECISION,
        comments TEXT,
        complex_name TEXT,
        complex_id TEXT,
        fire_num TEXT,
        decades TEXT,
        shape_area DOUBLE PRECISION,
        shape_length DOUBLE PRECISION,
        source_file TEXT NOT NULL,
        raw_properties JSONB NOT NULL,
        geom geometry(MultiPolygon, 3857) NOT NULL,
        imported_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS calfire_perimeters_objectid_idx ON calfire_perimeters (objectid)",
    "CREATE INDEX IF NOT EXISTS calfire_perimeters_geom_gix ON calfire_perimeters USING GIST (geom)",
    """
    CREATE TABLE IF NOT EXISTS clustering_runs (
        run_id UUID PRIMARY KEY,
        method TEXT NOT NULL CHECK (method IN ('connected_components', 'bounded_diameter')),
        max_distance_m DOUBLE PRECISION NOT NULL CHECK (max_distance_m > 0),
        max_time_delta_seconds DOUBLE PRECISION NOT NULL CHECK (max_time_delta_seconds > 0),
        algorithm_version TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        detection_count INTEGER NOT NULL CHECK (detection_count >= 0),
        group_count INTEGER NOT NULL CHECK (group_count >= 0),
        singleton_count INTEGER NOT NULL CHECK (singleton_count >= 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS candidate_groups (
        run_id UUID NOT NULL REFERENCES clustering_runs(run_id) ON DELETE CASCADE,
        candidate_id TEXT NOT NULL,
        detection_count INTEGER NOT NULL CHECK (detection_count > 0),
        start_time TIMESTAMPTZ NOT NULL,
        end_time TIMESTAMPTZ NOT NULL,
        west DOUBLE PRECISION NOT NULL,
        south DOUBLE PRECISION NOT NULL,
        east DOUBLE PRECISION NOT NULL,
        north DOUBLE PRECISION NOT NULL,
        detection_hashes JSONB NOT NULL,
        PRIMARY KEY (run_id, candidate_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS candidate_groups_run_idx ON candidate_groups (run_id, start_time, candidate_id)",
    """
    CREATE TABLE IF NOT EXISTS benchmark_datasets (
        dataset_id UUID PRIMARY KEY,
        label TEXT NOT NULL,
        seed BIGINT NOT NULL,
        detection_count INTEGER NOT NULL CHECK (detection_count > 0),
        generation_version TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS benchmark_detections (
        dataset_id UUID NOT NULL REFERENCES benchmark_datasets(dataset_id) ON DELETE CASCADE,
        detection_hash CHAR(64) NOT NULL,
        acquired_at TIMESTAMPTZ NOT NULL,
        latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
        longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
        PRIMARY KEY (dataset_id, detection_hash)
    )
    """,
    "CREATE INDEX IF NOT EXISTS benchmark_detections_order_idx ON benchmark_detections (dataset_id, acquired_at, detection_hash)",
    """
    CREATE TABLE IF NOT EXISTS clustering_jobs (
        job_id UUID PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        request_fingerprint CHAR(64) NOT NULL,
        dataset_id UUID REFERENCES benchmark_datasets(dataset_id),
        method TEXT NOT NULL CHECK (method IN ('connected_components', 'bounded_diameter')),
        max_distance_m DOUBLE PRECISION NOT NULL CHECK (max_distance_m > 0),
        max_time_delta_seconds DOUBLE PRECISION NOT NULL CHECK (max_time_delta_seconds > 0),
        algorithm_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'dead_lettered')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 5),
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        started_at TIMESTAMPTZ,
        finished_at TIMESTAMPTZ,
        worker_id TEXT,
        lease_expires_at TIMESTAMPTZ,
        next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        dead_lettered_at TIMESTAMPTZ,
        replayed_count INTEGER NOT NULL DEFAULT 0,
        last_error TEXT
    )
    """,
    "ALTER TABLE clustering_jobs ADD COLUMN IF NOT EXISTS request_fingerprint CHAR(64)",
    "ALTER TABLE clustering_jobs ADD COLUMN IF NOT EXISTS dataset_id UUID REFERENCES benchmark_datasets(dataset_id)",
    "ALTER TABLE clustering_jobs ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()",
    "ALTER TABLE clustering_jobs ADD COLUMN IF NOT EXISTS dead_lettered_at TIMESTAMPTZ",
    "ALTER TABLE clustering_jobs ADD COLUMN IF NOT EXISTS replayed_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE clustering_jobs ALTER COLUMN created_at SET DEFAULT clock_timestamp()",
    "ALTER TABLE clustering_jobs DROP CONSTRAINT IF EXISTS clustering_jobs_status_check",
    "ALTER TABLE clustering_jobs ADD CONSTRAINT clustering_jobs_status_check CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'dead_lettered'))",
    "CREATE INDEX IF NOT EXISTS clustering_jobs_queue_idx ON clustering_jobs (status, created_at, job_id)",
    "CREATE INDEX IF NOT EXISTS clustering_jobs_claim_idx ON clustering_jobs (next_attempt_at, created_at, job_id) WHERE status = 'queued'",
    "CREATE INDEX IF NOT EXISTS clustering_jobs_lease_idx ON clustering_jobs (lease_expires_at) WHERE status = 'running'",
    """
    CREATE TABLE IF NOT EXISTS clustering_dlq (
        job_id UUID PRIMARY KEY REFERENCES clustering_jobs(job_id) ON DELETE CASCADE,
        idempotency_key TEXT NOT NULL,
        method TEXT NOT NULL,
        max_distance_m DOUBLE PRECISION NOT NULL,
        max_time_delta_seconds DOUBLE PRECISION NOT NULL,
        dataset_id UUID,
        attempts INTEGER NOT NULL,
        last_error TEXT,
        dead_lettered_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        replayed_at TIMESTAMPTZ,
        replay_count INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS clustering_dlq_dead_lettered_idx ON clustering_dlq (dead_lettered_at DESC)",
)


def create_schema(connection: object) -> None:
    """Create the local schema and spatial indexes if they do not exist."""
    for statement in SCHEMA_STATEMENTS:
        connection.execute(statement)  # type: ignore[attr-defined]
    from wildfirewatch.clustering_queue import canonical_request_fingerprint

    unfilled = connection.execute(
        """SELECT idempotency_key, method, max_distance_m, max_time_delta_seconds, dataset_id
           FROM clustering_jobs WHERE request_fingerprint IS NULL"""
    ).fetchall()  # type: ignore[attr-defined]
    for job in unfilled:
        fingerprint = canonical_request_fingerprint(
            method=job["method"],
            max_distance_m=job["max_distance_m"],
            max_time_delta_seconds=job["max_time_delta_seconds"],
            dataset_id=job["dataset_id"],
        )
        connection.execute(  # type: ignore[attr-defined]
            "UPDATE clustering_jobs SET request_fingerprint = %s WHERE idempotency_key = %s",
            (fingerprint, job["idempotency_key"]),
        )
    connection.execute(  # type: ignore[attr-defined]
        "ALTER TABLE clustering_jobs ALTER COLUMN request_fingerprint SET NOT NULL"
    )

"""Initial PostGIS schema for WildfireWatch.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-13
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")
    op.execute(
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
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS firms_detections_acquired_at_idx "
        "ON firms_detections (acquired_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS firms_detections_geom_gix "
        "ON firms_detections USING GIST (geom)"
    )
    op.execute(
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
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS calfire_perimeters_objectid_idx "
        "ON calfire_perimeters (objectid)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS calfire_perimeters_geom_gix "
        "ON calfire_perimeters USING GIST (geom)"
    )
    op.execute(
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
        """
    )
    op.execute(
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
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS candidate_groups_run_idx "
        "ON candidate_groups (run_id, start_time, candidate_id)"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS benchmark_datasets (
            dataset_id UUID PRIMARY KEY,
            label TEXT NOT NULL,
            seed BIGINT NOT NULL,
            detection_count INTEGER NOT NULL CHECK (detection_count > 0),
            generation_version TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS benchmark_detections (
            dataset_id UUID NOT NULL REFERENCES benchmark_datasets(dataset_id) ON DELETE CASCADE,
            detection_hash CHAR(64) NOT NULL,
            acquired_at TIMESTAMPTZ NOT NULL,
            latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
            longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
            PRIMARY KEY (dataset_id, detection_hash)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS benchmark_detections_order_idx "
        "ON benchmark_detections (dataset_id, acquired_at, detection_hash)"
    )
    op.execute(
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
            status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
            attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 5),
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ,
            worker_id TEXT,
            lease_expires_at TIMESTAMPTZ,
            last_error TEXT
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS clustering_jobs_queue_idx "
        "ON clustering_jobs (status, created_at, job_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS clustering_jobs_lease_idx "
        "ON clustering_jobs (lease_expires_at) WHERE status = 'running'"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS clustering_jobs CASCADE")
    op.execute("DROP TABLE IF EXISTS benchmark_detections CASCADE")
    op.execute("DROP TABLE IF EXISTS benchmark_datasets CASCADE")
    op.execute("DROP TABLE IF EXISTS candidate_groups CASCADE")
    op.execute("DROP TABLE IF EXISTS clustering_runs CASCADE")
    op.execute("DROP TABLE IF EXISTS calfire_perimeters CASCADE")
    op.execute("DROP TABLE IF EXISTS firms_detections CASCADE")

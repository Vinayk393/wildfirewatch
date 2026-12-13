"""Add spatial geography GiST index, composite claim index, backoff scheduling, and DLQ.

Revision ID: 0002_indexes_backoff_dlq
Revises: 0001_initial_schema
Create Date: 2026-12-13
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0002_indexes_backoff_dlq"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Spatial geography GiST index for meter-based ST_DWithin proximity queries
    op.execute(
        "CREATE INDEX IF NOT EXISTS firms_detections_geog_gix "
        "ON firms_detections USING GIST ((geom::geography))"
    )
    # Composite ordering index for deterministic clustering scans
    op.execute(
        "CREATE INDEX IF NOT EXISTS firms_detections_acquired_at_hash_idx "
        "ON firms_detections (acquired_at, detection_hash)"
    )

    # Exponential backoff & DLQ columns on clustering_jobs
    op.execute(
        "ALTER TABLE clustering_jobs "
        "ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()"
    )
    op.execute(
        "ALTER TABLE clustering_jobs "
        "ADD COLUMN IF NOT EXISTS dead_lettered_at TIMESTAMPTZ"
    )
    op.execute(
        "ALTER TABLE clustering_jobs "
        "ADD COLUMN IF NOT EXISTS replayed_count INTEGER NOT NULL DEFAULT 0"
    )
    op.execute(
        "ALTER TABLE clustering_jobs DROP CONSTRAINT IF EXISTS clustering_jobs_status_check"
    )
    op.execute(
        "ALTER TABLE clustering_jobs ADD CONSTRAINT clustering_jobs_status_check "
        "CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'dead_lettered'))"
    )
    # Partial composite index for SKIP LOCKED worker claim queries
    op.execute(
        "CREATE INDEX IF NOT EXISTS clustering_jobs_claim_idx "
        "ON clustering_jobs (next_attempt_at, created_at, job_id) "
        "WHERE status = 'queued'"
    )

    # Dead Letter Queue table for exhausted jobs and replay audit trail
    op.execute(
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
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS clustering_dlq_dead_lettered_idx "
        "ON clustering_dlq (dead_lettered_at DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS clustering_dlq CASCADE")
    op.execute("DROP INDEX IF EXISTS clustering_jobs_claim_idx")
    op.execute(
        "ALTER TABLE clustering_jobs DROP CONSTRAINT IF EXISTS clustering_jobs_status_check"
    )
    op.execute(
        "ALTER TABLE clustering_jobs ADD CONSTRAINT clustering_jobs_status_check "
        "CHECK (status IN ('queued', 'running', 'succeeded', 'failed'))"
    )
    op.execute("ALTER TABLE clustering_jobs DROP COLUMN IF EXISTS replayed_count")
    op.execute("ALTER TABLE clustering_jobs DROP COLUMN IF EXISTS dead_lettered_at")
    op.execute("ALTER TABLE clustering_jobs DROP COLUMN IF EXISTS next_attempt_at")
    op.execute("DROP INDEX IF EXISTS firms_detections_acquired_at_hash_idx")
    op.execute("DROP INDEX IF EXISTS firms_detections_geog_gix")

"""Postgres-backed queue operations for clustering jobs."""

from __future__ import annotations

import hashlib
import json
import os
import random
from typing import Any
from uuid import UUID, uuid4

from wildfirewatch.clustering_runs import ALGORITHM_VERSION, METHODS
from wildfirewatch.observability import (
    JOB_DEAD_LETTERED_TOTAL,
    JOB_REPLAYED_TOTAL,
    JOB_RETRIES_TOTAL,
)


MAX_JOB_ATTEMPTS = 3


def compute_backoff_seconds(
    attempts: int,
    *,
    base_seconds: float | None = None,
    max_seconds: float | None = None,
    jitter_ratio: float | None = None,
) -> float:
    """Compute exponential backoff delay with uniform positive jitter."""
    base = float(os.environ.get("WILDFIREWATCH_BACKOFF_BASE_SECONDS", "2.0")) if base_seconds is None else base_seconds
    cap = float(os.environ.get("WILDFIREWATCH_BACKOFF_MAX_SECONDS", "60.0")) if max_seconds is None else max_seconds
    jitter = float(os.environ.get("WILDFIREWATCH_BACKOFF_JITTER_RATIO", "0.25")) if jitter_ratio is None else jitter_ratio
    exponent = max(0, attempts - 1)
    delay = min(cap, base * (2 ** exponent))
    return max(0.0, delay + random.uniform(0.0, delay * jitter))


class IdempotencyConflict(ValueError):
    """The idempotency key was already used for different request parameters."""


def canonical_request_fingerprint(
    *, method: str, max_distance_m: float, max_time_delta_seconds: float,
    dataset_id: UUID | str | None = None,
) -> str:
    """Hash the normalized JSON representation of the public run request."""
    canonical = json.dumps(
        dict({
            "method": method,
            "max_distance_m": float(max_distance_m),
            "max_time_delta_seconds": float(max_time_delta_seconds),
        }, **({"dataset_id": str(dataset_id)} if dataset_id is not None else {})),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def enqueue_clustering_job(
    connection: Any,
    *,
    idempotency_key: str,
    method: str,
    max_distance_m: float,
    max_time_delta_seconds: float,
    dataset_id: UUID | None = None,
) -> tuple[dict[str, Any], bool]:
    if method not in METHODS:
        raise ValueError("unsupported clustering method")
    key = idempotency_key.strip()
    if not key or len(key) > 200:
        raise ValueError("Idempotency-Key must contain 1 to 200 non-whitespace characters")
    fingerprint = canonical_request_fingerprint(
        method=method,
        max_distance_m=max_distance_m,
        max_time_delta_seconds=max_time_delta_seconds,
        dataset_id=dataset_id,
    )
    job_id = uuid4()
    row = connection.execute(
        """INSERT INTO clustering_jobs
           (job_id, idempotency_key, request_fingerprint, dataset_id, method,
            max_distance_m, max_time_delta_seconds, algorithm_version, status, max_attempts)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s)
           ON CONFLICT (idempotency_key) DO NOTHING
           RETURNING job_id, request_fingerprint, dataset_id, method, max_distance_m, max_time_delta_seconds,
                     algorithm_version, status, attempts, max_attempts, created_at""",
        (
            job_id, key, fingerprint, dataset_id, method, max_distance_m, max_time_delta_seconds,
            ALGORITHM_VERSION, MAX_JOB_ATTEMPTS,
        ),
    ).fetchone()
    if row is not None:
        return dict(row), True

    existing = connection.execute(
        """SELECT job_id, request_fingerprint, dataset_id, method, max_distance_m, max_time_delta_seconds,
                  algorithm_version, status, attempts, max_attempts, created_at
           FROM clustering_jobs WHERE idempotency_key = %s""",
        (key,),
    ).fetchone()
    if existing is None:
        raise RuntimeError("job enqueue conflict could not be resolved")
    existing_fingerprint = existing["request_fingerprint"]
    if existing_fingerprint is None:
        # Supports a rolling upgrade if an API instance sees a pre-migration row.
        existing_fingerprint = canonical_request_fingerprint(
            method=existing["method"],
            max_distance_m=existing["max_distance_m"],
            max_time_delta_seconds=existing["max_time_delta_seconds"],
            dataset_id=existing["dataset_id"],
        )
        connection.execute(
            "UPDATE clustering_jobs SET request_fingerprint = %s WHERE idempotency_key = %s",
            (existing_fingerprint, key),
        )
    if existing_fingerprint != fingerprint:
        raise IdempotencyConflict("Idempotency-Key was already used with different parameters")
    return dict(existing), False


def _move_to_dlq(connection: Any, *, job_id: UUID, last_error: str) -> None:
    connection.execute(
        """INSERT INTO clustering_dlq (
               job_id, idempotency_key, method, max_distance_m,
               max_time_delta_seconds, dataset_id, attempts, last_error, dead_lettered_at
           )
           SELECT job_id, idempotency_key, method, max_distance_m,
                  max_time_delta_seconds, dataset_id, attempts, %s, clock_timestamp()
           FROM clustering_jobs
           WHERE job_id = %s
           ON CONFLICT (job_id) DO UPDATE SET
               attempts = EXCLUDED.attempts,
               last_error = EXCLUDED.last_error,
               dead_lettered_at = EXCLUDED.dead_lettered_at""",
        (last_error, job_id),
    )


def recover_expired_jobs(connection: Any) -> tuple[int, int]:
    """Requeue expired leases with exponential backoff+jitter or move exhausted jobs to DLQ."""
    expired = connection.execute(
        """SELECT job_id, attempts, max_attempts
           FROM clustering_jobs
           WHERE status = 'running' AND lease_expires_at <= clock_timestamp()
           FOR UPDATE SKIP LOCKED"""
    ).fetchall()
    requeued = 0
    dead_lettered = 0
    for row in expired:
        job_id = row["job_id"]
        if row["attempts"] < row["max_attempts"]:
            backoff = compute_backoff_seconds(row["attempts"])
            connection.execute(
                """UPDATE clustering_jobs
                   SET status = 'queued', worker_id = NULL, lease_expires_at = NULL,
                       finished_at = NULL,
                       next_attempt_at = clock_timestamp() + (%s * interval '1 second'),
                       last_error = 'worker lease expired; queued for retry'
                   WHERE job_id = %s""",
                (backoff, job_id),
            )
            JOB_RETRIES_TOTAL.labels(reason="lease_expired").inc()
            requeued += 1
        else:
            err = "worker lease expired; retry limit reached"
            connection.execute(
                """UPDATE clustering_jobs
                   SET status = 'dead_lettered', worker_id = NULL, lease_expires_at = NULL,
                       finished_at = clock_timestamp(), dead_lettered_at = clock_timestamp(),
                       last_error = %s
                   WHERE job_id = %s""",
                (err, job_id),
            )
            _move_to_dlq(connection, job_id=job_id, last_error=err)
            JOB_DEAD_LETTERED_TOTAL.inc()
            dead_lettered += 1
    return requeued, dead_lettered


def record_job_failure(
    connection: Any,
    *,
    job_id: UUID,
    worker_id: str,
    error_message: str,
) -> str:
    """Apply exponential backoff+jitter on retryable failure, or move to DLQ if exhausted."""
    row = connection.execute(
        """SELECT attempts, max_attempts
           FROM clustering_jobs
           WHERE job_id = %s AND status = 'running' AND worker_id = %s
           FOR UPDATE""",
        (job_id, worker_id),
    ).fetchone()
    if row is None:
        return "lost_ownership"
    if row["attempts"] < row["max_attempts"]:
        backoff = compute_backoff_seconds(row["attempts"])
        connection.execute(
            """UPDATE clustering_jobs
               SET status = 'queued', finished_at = NULL,
                   worker_id = NULL, lease_expires_at = NULL,
                   next_attempt_at = clock_timestamp() + (%s * interval '1 second'),
                   last_error = %s
               WHERE job_id = %s AND status = 'running' AND worker_id = %s""",
            (backoff, error_message, job_id, worker_id),
        )
        JOB_RETRIES_TOTAL.labels(reason="processing_error").inc()
        return "queued"
    connection.execute(
        """UPDATE clustering_jobs
           SET status = 'dead_lettered', finished_at = clock_timestamp(),
               dead_lettered_at = clock_timestamp(),
               worker_id = NULL, lease_expires_at = NULL,
               last_error = %s
           WHERE job_id = %s AND status = 'running' AND worker_id = %s""",
        (error_message, job_id, worker_id),
    )
    _move_to_dlq(connection, job_id=job_id, last_error=error_message)
    JOB_DEAD_LETTERED_TOTAL.inc()
    return "dead_lettered"


def list_dlq_jobs(connection: Any, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    rows = connection.execute(
        """SELECT job_id, idempotency_key, method, max_distance_m,
                  max_time_delta_seconds, dataset_id, attempts, last_error,
                  dead_lettered_at, replayed_at, replay_count
           FROM clustering_dlq
           ORDER BY dead_lettered_at DESC, job_id
           LIMIT %s OFFSET %s""",
        (limit, offset),
    ).fetchall()
    return [dict(row) for row in rows]


def replay_dlq_job(connection: Any, *, job_id: UUID) -> tuple[dict[str, Any] | None, str]:
    """Replay a dead-lettered job back into the queue with zero duplicate execution."""
    job = connection.execute(
        """SELECT job_id, status, attempts, max_attempts, replayed_count
           FROM clustering_jobs
           WHERE job_id = %s
           FOR UPDATE""",
        (job_id,),
    ).fetchone()
    if job is None:
        return None, "not_found"
    if job["status"] == "succeeded":
        return dict(job), "already_succeeded"
    if job["status"] not in ("dead_lettered", "failed"):
        return dict(job), "not_dead_lettered"
    updated = connection.execute(
        """UPDATE clustering_jobs
           SET status = 'queued',
               attempts = 0,
               next_attempt_at = clock_timestamp(),
               finished_at = NULL,
               dead_lettered_at = NULL,
               worker_id = NULL,
               lease_expires_at = NULL,
               last_error = NULL,
               replayed_count = replayed_count + 1
           WHERE job_id = %s
           RETURNING job_id, dataset_id, method, max_distance_m, max_time_delta_seconds,
                     algorithm_version, status, attempts, max_attempts, created_at,
                     replayed_count, next_attempt_at""",
        (job_id,),
    ).fetchone()
    connection.execute(
        """UPDATE clustering_dlq
           SET replayed_at = clock_timestamp(), replay_count = replay_count + 1
           WHERE job_id = %s""",
        (job_id,),
    )
    JOB_REPLAYED_TOTAL.inc()
    return dict(updated), "replayed"


def claim_next_job(connection: Any, *, worker_id: str, lease_seconds: int = 120) -> dict[str, Any] | None:
    """Recover stale claims and atomically claim one eligible queued job with SKIP LOCKED."""
    if not worker_id or lease_seconds < 1:
        raise ValueError("worker_id and a positive lease_seconds are required")
    recover_expired_jobs(connection)
    row = connection.execute(
        """WITH next_job AS (
               SELECT job_id FROM clustering_jobs
               WHERE status = 'queued'
                 AND next_attempt_at <= clock_timestamp()
               ORDER BY next_attempt_at, created_at, job_id
               FOR UPDATE SKIP LOCKED
               LIMIT 1
           )
           UPDATE clustering_jobs AS job
           SET status = 'running', attempts = job.attempts + 1,
               started_at = COALESCE(job.started_at, clock_timestamp()),
               worker_id = %s,
               lease_expires_at = clock_timestamp() + (%s * interval '1 second'),
               last_error = NULL
           FROM next_job
           WHERE job.job_id = next_job.job_id
           RETURNING job.job_id, job.dataset_id, job.method, job.max_distance_m,
                     job.max_time_delta_seconds, job.algorithm_version,
                     job.status, job.attempts, job.max_attempts, job.created_at,
                     job.worker_id, job.replayed_count""",
        (worker_id, lease_seconds),
    ).fetchone()
    return dict(row) if row is not None else None

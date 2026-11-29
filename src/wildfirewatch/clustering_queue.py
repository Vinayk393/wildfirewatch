"""Postgres-backed queue operations for clustering jobs."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import UUID, uuid4

from wildfirewatch.clustering_runs import ALGORITHM_VERSION, METHODS


MAX_JOB_ATTEMPTS = 3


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


def recover_expired_jobs(connection: Any) -> tuple[int, int]:
    """Requeue expired leases or fail them once the configured retry limit is used."""
    requeued = connection.execute(
        """UPDATE clustering_jobs
           SET status = 'queued', worker_id = NULL, lease_expires_at = NULL,
               finished_at = NULL, last_error = 'worker lease expired; queued for retry'
           WHERE status = 'running' AND lease_expires_at <= clock_timestamp()
             AND attempts < max_attempts"""
    ).rowcount
    failed = connection.execute(
        """UPDATE clustering_jobs
           SET status = 'failed', worker_id = NULL, lease_expires_at = NULL,
               finished_at = clock_timestamp(), last_error = 'worker lease expired; retry limit reached'
           WHERE status = 'running' AND lease_expires_at <= clock_timestamp()
             AND attempts >= max_attempts"""
    ).rowcount
    return requeued, failed


def claim_next_job(connection: Any, *, worker_id: str, lease_seconds: int = 120) -> dict[str, Any] | None:
    """Recover stale claims and atomically claim one queued job with SKIP LOCKED."""
    if not worker_id or lease_seconds < 1:
        raise ValueError("worker_id and a positive lease_seconds are required")
    recover_expired_jobs(connection)
    row = connection.execute(
        """WITH next_job AS (
               SELECT job_id FROM clustering_jobs
               WHERE status = 'queued'
               ORDER BY created_at, job_id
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
                     job.worker_id""",
        (worker_id, lease_seconds),
    ).fetchone()
    return dict(row) if row is not None else None

"""Worker loop for local Postgres-backed clustering jobs."""

from __future__ import annotations

import argparse
import logging
import os
import socket
import time
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from wildfirewatch.clustering_queue import claim_next_job, record_job_failure
from wildfirewatch.clustering_runs import run_clustering
from wildfirewatch.database import create_schema
from wildfirewatch.observability import (
    JOB_DURATION_SECONDS,
    configure_logging,
    configure_tracing,
    get_tracer,
)


logger = logging.getLogger("wildfirewatch.worker")
tracer = get_tracer("wildfirewatch.worker")
DEFAULT_LEASE_SECONDS = 120


def _connect() -> Any:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(database_url, row_factory=dict_row)


def claim_job(*, worker_id: str, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> dict[str, Any] | None:
    with _connect() as connection:
        return claim_next_job(connection, worker_id=worker_id, lease_seconds=lease_seconds)


def process_claimed_job(job: dict[str, Any], *, worker_id: str) -> bool:
    """Process and commit a claimed job; return false if ownership was lost."""
    job_id: UUID = job["job_id"]
    method = str(job.get("method", "unknown"))
    started = time.monotonic()
    with tracer.start_as_current_span("worker.process_claimed_job") as span:
        span.set_attribute("wildfirewatch.job_id", str(job_id))
        span.set_attribute("wildfirewatch.worker_id", worker_id)
        span.set_attribute("wildfirewatch.method", method)
        try:
            with _connect() as connection:
                owned = connection.execute(
                    """SELECT status, worker_id, method, max_distance_m, max_time_delta_seconds,
                              algorithm_version, created_at, dataset_id
                       FROM clustering_jobs WHERE job_id = %s FOR UPDATE""",
                    (job_id,),
                ).fetchone()
                if owned is None or owned["status"] != "running" or owned["worker_id"] != worker_id:
                    return False
                if owned["algorithm_version"] != job["algorithm_version"]:
                    raise RuntimeError("queued algorithm version is not available in this worker")
                detection_rows = None
                if owned["dataset_id"] is not None:
                    detection_rows = connection.execute(
                        """SELECT detection_hash, acquired_at, latitude, longitude
                           FROM benchmark_detections WHERE dataset_id = %s
                           ORDER BY acquired_at, detection_hash""",
                        (owned["dataset_id"],),
                    ).fetchall()
                run_clustering(
                    connection,
                    method=owned["method"],
                    max_distance_m=owned["max_distance_m"],
                    max_time_delta_seconds=owned["max_time_delta_seconds"],
                    run_id=job_id,
                    created_at=owned["created_at"],
                    detection_rows=detection_rows,
                )
                connection.execute(
                    """UPDATE clustering_jobs
                       SET status = 'succeeded', finished_at = clock_timestamp(),
                           worker_id = NULL, lease_expires_at = NULL, last_error = NULL
                       WHERE job_id = %s AND status = 'running' AND worker_id = %s""",
                    (job_id, worker_id),
                )
            JOB_DURATION_SECONDS.labels(method=method, status="succeeded").observe(time.monotonic() - started)
            return True
        except Exception as error:
            # Do not persist database exception text; it can contain connection details.
            safe_error = f"processing failed ({type(error).__name__})"
            with _connect() as connection:
                outcome = record_job_failure(
                    connection,
                    job_id=job_id,
                    worker_id=worker_id,
                    error_message=safe_error,
                )
            JOB_DURATION_SECONDS.labels(method=method, status=outcome).observe(time.monotonic() - started)
            logger.warning(
                "job %s processing failed; policy applied",
                job_id,
                extra={"job_id": str(job_id), "worker_id": worker_id, "outcome": outcome},
            )
            return outcome != "lost_ownership"


def run_once(*, worker_id: str, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> bool:
    job = claim_job(worker_id=worker_id, lease_seconds=lease_seconds)
    if job is None:
        return False
    finished = process_claimed_job(job, worker_id=worker_id)
    if finished:
        logger.info("job %s processed", job["job_id"])
    else:
        logger.info("job %s claim was no longer owned", job["job_id"])
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the local WildfireWatch clustering worker")
    parser.add_argument("--once", action="store_true", help="claim at most one job and exit")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--lease-seconds", type=int, default=DEFAULT_LEASE_SECONDS)
    parser.add_argument("--worker-id", default=f"{socket.gethostname()}-{os.getpid()}")
    args = parser.parse_args(argv)
    if args.poll_seconds <= 0 or args.lease_seconds < 1:
        parser.error("poll and lease intervals must be positive")
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
    configure_tracing("wildfirewatch-worker")
    try:
        with _connect() as connection:
            create_schema(connection)
        while True:
            worked = run_once(worker_id=args.worker_id, lease_seconds=args.lease_seconds)
            if args.once:
                return 0
            if not worked:
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        logger.info("worker stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())

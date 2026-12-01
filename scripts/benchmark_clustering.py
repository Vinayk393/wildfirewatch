"""Repeatable local end-to-end benchmark for queued clustering jobs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

import psycopg


GENERATION_VERSION = "uniform-ca-v1"
GENERATION_NAMESPACE = uuid5(NAMESPACE_URL, "wildfirewatch/benchmark/uniform-ca-v1")
DEFAULT_SIZES = "1000,2500,5000"
DEFAULT_METHODS = "connected_components,bounded_diameter"
DEFAULT_API_URL = os.environ.get("WILDFIREWATCH_API_URL", "http://127.0.0.1:8000")
DEFAULT_START_TIME = datetime(2025, 1, 1, tzinfo=timezone.utc)
CALIFORNIA_BOUNDS = {"west": -125.0, "south": 32.0, "east": -114.0, "north": 42.0}


def _csv_values(value: str, label: str, *, integer: bool = False) -> list[Any]:
    try:
        values = [int(part.strip()) if integer else part.strip() for part in value.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError(f"{label} must be comma-separated values") from None
    if not values or any(not item for item in values):
        raise argparse.ArgumentTypeError(f"{label} must not be empty")
    return values


def _timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("API timestamps must include a timezone")
    return result.astimezone(timezone.utc)


def ensure_synthetic_dataset(database_url: str, *, size: int, seed: int) -> tuple[str, dict[str, Any]]:
    dataset_id = uuid5(GENERATION_NAMESPACE, f"{GENERATION_VERSION}:{seed}:{size}")
    label = f"synthetic uniform California coordinates n={size} seed={seed}; not fire data"
    rng = random.Random(seed)
    rows = []
    for index in range(size):
        latitude = rng.uniform(CALIFORNIA_BOUNDS["south"], CALIFORNIA_BOUNDS["north"])
        longitude = rng.uniform(CALIFORNIA_BOUNDS["west"], CALIFORNIA_BOUNDS["east"])
        seconds = rng.randrange(0, 72 * 60 * 60)
        acquired_at = DEFAULT_START_TIME + timedelta(seconds=seconds)
        digest = hashlib.sha256(f"wildfirewatch:{GENERATION_VERSION}:{seed}:{index}".encode()).hexdigest()
        rows.append((dataset_id, digest, acquired_at, latitude, longitude))

    with psycopg.connect(database_url) as connection:
        connection.execute(
            """INSERT INTO benchmark_datasets
               (dataset_id, label, seed, detection_count, generation_version)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (dataset_id) DO UPDATE SET
                 label = EXCLUDED.label, seed = EXCLUDED.seed,
                 detection_count = EXCLUDED.detection_count,
                 generation_version = EXCLUDED.generation_version""",
            (dataset_id, label, seed, size, GENERATION_VERSION),
        )
        with connection.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO benchmark_detections
                   (dataset_id, detection_hash, acquired_at, latitude, longitude)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (dataset_id, detection_hash) DO NOTHING""",
                rows,
            )
        actual_count = connection.execute(
            "SELECT count(*) FROM benchmark_detections WHERE dataset_id = %s", (dataset_id,),
        ).fetchone()[0]
        if actual_count != size:
            raise RuntimeError(f"synthetic dataset row count mismatch: expected {size}, found {actual_count}")
    return str(dataset_id), {
        "dataset_id": str(dataset_id),
        "label": label,
        "detection_count": size,
        "seed": seed,
        "generation_version": GENERATION_VERSION,
        "coordinate_bounds": CALIFORNIA_BOUNDS,
        "time_range_utc": [DEFAULT_START_TIME.isoformat(), (DEFAULT_START_TIME + timedelta(hours=72)).isoformat()],
        "representation_note": "uniformly generated coordinates and timestamps; not modeled on real fires",
    }


def _request_json(url: str, payload: dict[str, Any] | None = None, *, headers: dict[str, str] | None = None) -> dict[str, Any]:
    body = json.dumps(payload).encode() if payload is not None else None
    request_headers = dict(headers or {})
    if body is not None:
        request_headers["content-type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=request_headers, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def benchmark_job(
    *,
    api_url: str,
    benchmark_id: str,
    name: str,
    dataset_id: str | None,
    method: str,
    distance_m: float,
    time_seconds: float,
    repetition: int,
    timeout_seconds: float,
    poll_seconds: float,
) -> dict[str, Any]:
    idempotency_key = f"local-benchmark:{benchmark_id}:{name}:{method}:{repetition}"
    payload: dict[str, Any] = {
        "method": method,
        "max_distance_m": distance_m,
        "max_time_delta_seconds": time_seconds,
    }
    if dataset_id is not None:
        payload["dataset_id"] = dataset_id
    submission_started = time.perf_counter()
    accepted = _request_json(
        f"{api_url}/clustering/runs",
        payload,
        headers={"Idempotency-Key": idempotency_key},
    )
    submission_latency = time.perf_counter() - submission_started
    if accepted["duplicate_submission"]:
        raise RuntimeError("benchmark idempotency key unexpectedly matched a prior job")
    job_id = str(accepted["job_id"])
    deadline = time.monotonic() + timeout_seconds
    result: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        result = _request_json(f"{api_url}/clustering/runs/{job_id}")
        if result["job"]["status"] in ("succeeded", "failed"):
            break
        time.sleep(poll_seconds)
    if result is None or result["job"]["status"] not in ("succeeded", "failed"):
        raise TimeoutError(f"benchmark job {job_id} did not reach a terminal state")
    job = result["job"]
    run = result["run"]
    created_at = _timestamp(job["created_at"])
    started_at = _timestamp(job["started_at"]) if job["started_at"] else None
    finished_at = _timestamp(job["finished_at"]) if job["finished_at"] else None
    return {
        "job_id": job_id,
        "dataset": name,
        "method": method,
        "repetition": repetition,
        "status": job["status"],
        "api_submission_latency_seconds": submission_latency,
        "queue_wait_seconds": (started_at - created_at).total_seconds() if started_at else None,
        "processing_seconds": (finished_at - started_at).total_seconds() if finished_at and started_at else None,
        "retry_count": max(0, job["attempts"] - 1),
        "attempts": job["attempts"],
        "detection_count": run["detection_count"] if run else None,
        "group_count": run["group_count"] if run else None,
        "singleton_count": run["singleton_count"] if run else None,
        "error": job["last_error"],
    }


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries = []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault((record["dataset"], record["method"]), []).append(record)
    for (dataset, method), members in groups.items():
        completed = [item for item in members if item["status"] == "succeeded"]
        summary: dict[str, Any] = {
            "dataset": dataset,
            "method": method,
            "jobs_submitted": len(members),
            "completion_rate": len(completed) / len(members),
            "retry_count_total": sum(item["retry_count"] for item in members),
        }
        for field in ("api_submission_latency_seconds", "queue_wait_seconds", "processing_seconds"):
            values = [item[field] for item in completed if item[field] is not None]
            summary[field + "_median"] = statistics.median(values) if values else None
            summary[field + "_min"] = min(values) if values else None
            summary[field + "_max"] = max(values) if values else None
        summaries.append(summary)
    return summaries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark local asynchronous clustering jobs")
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    parser.add_argument("--synthetic-sizes", default=DEFAULT_SIZES)
    parser.add_argument("--methods", default=DEFAULT_METHODS)
    parser.add_argument("--seed", type=int, default=20261129)
    parser.add_argument("--repetitions", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--distance-m", type=float, default=1000.0)
    parser.add_argument("--time-window-seconds", type=float, default=21600.0)
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--poll-seconds", type=float, default=0.2)
    args = parser.parse_args(argv)
    sizes = _csv_values(args.synthetic_sizes, "synthetic-sizes", integer=True)
    methods = _csv_values(args.methods, "methods")
    valid_methods = {"connected_components", "bounded_diameter"}
    if any(method not in valid_methods for method in methods):
        parser.error("methods must be connected_components and/or bounded_diameter")
    if args.repetitions < 1 or args.warmup < 0 or any(size <= 452 for size in sizes):
        parser.error("repetitions must be positive and each synthetic size must exceed 452")
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        parser.error("run this script inside the API container with DATABASE_URL configured")

    datasets: list[tuple[str, str | None, dict[str, Any]]] = [
        ("imported-452", None, {"dataset_id": None, "label": "the complete imported firms_detections table"}),
    ]
    for size in sizes:
        dataset_id, metadata = ensure_synthetic_dataset(database_url, size=size, seed=args.seed)
        datasets.append((f"synthetic-uniform-ca-{size}", dataset_id, metadata))

    benchmark_id = str(uuid4())
    records: list[dict[str, Any]] = []
    for name, dataset_id, _metadata in datasets:
        for method in methods:
            for repetition in range(1, args.repetitions + args.warmup + 1):
                observation = benchmark_job(
                    api_url=args.api_url.rstrip("/"),
                    benchmark_id=benchmark_id,
                    name=name,
                    dataset_id=dataset_id,
                    method=method,
                    distance_m=args.distance_m,
                    time_seconds=args.time_window_seconds,
                    repetition=repetition,
                    timeout_seconds=args.timeout_seconds,
                    poll_seconds=args.poll_seconds,
                )
                if repetition > args.warmup:
                    records.append(observation)
    report = {
        "benchmark_id": benchmark_id,
        "reported_at_utc": datetime.now(timezone.utc).isoformat(),
        "machine": {
            "host_description": os.environ.get("WILDFIREWATCH_BENCHMARK_HOST", "unspecified by container; record host details alongside this report"),
            "docker_daemon_architecture": os.environ.get("WILDFIREWATCH_DOCKER_ARCHITECTURE", "not supplied"),
            "api_image_architecture": os.environ.get("WILDFIREWATCH_API_IMAGE_ARCHITECTURE", "not supplied"),
            "postgis_image_architecture": os.environ.get("WILDFIREWATCH_POSTGIS_IMAGE_ARCHITECTURE", "not supplied"),
            "container_system": platform.system(),
            "container_architecture": platform.machine(),
            "python": platform.python_version(),
        },
        "invocation": ["python", "-m", "scripts.benchmark_clustering", *(argv if argv is not None else sys.argv[1:])],
        "parameters": {
            "methods": methods,
            "distance_m": args.distance_m,
            "time_window_seconds": args.time_window_seconds,
            "repetitions": args.repetitions,
            "warmup_per_configuration": args.warmup,
            "concurrency": 1,
            "client_poll_seconds": args.poll_seconds,
            "worker_idle_poll_seconds": 2,
            "seed": args.seed,
            "synthetic_sizes": sizes,
            "synthetic_generator": GENERATION_VERSION,
        },
        "datasets": [metadata for _, _, metadata in datasets],
        "records": records,
        "summary": summarize(records),
        "limitations": [
            "Synthetic detections are uniform generated coordinates and timestamps, not real data or fire simulations.",
            "Wall-clock values describe this local Compose run only and are not general performance claims.",
        ],
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if all(item["status"] == "succeeded" for item in records) else 1


if __name__ == "__main__":
    raise SystemExit(main())

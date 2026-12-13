"""Local API for imported samples and reproducible candidate-clustering runs."""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Literal
from uuid import UUID
from pathlib import Path

import psycopg
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from pydantic import BaseModel, Field
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from wildfirewatch.clustering_queue import (
    IdempotencyConflict,
    enqueue_clustering_job,
    list_dlq_jobs,
    replay_dlq_job,
)
from wildfirewatch.observability import (
    HTTP_REQUESTS_TOTAL,
    HTTP_REQUEST_DURATION_SECONDS,
    configure_logging,
    configure_tracing,
    refresh_queue_metrics,
    render_prometheus_metrics,
)

configure_logging()
configure_tracing("wildfirewatch-api")
logger = logging.getLogger("wildfirewatch.api")


app = FastAPI(
    title="WildfireWatch — Geospatial Clustering & Job Service",
    description=(
        "Local educational prototype. Not an emergency alert system and not "
        "for life-safety decisions."
    ),
    version="0.2.0",
)
FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
try:
    PsycopgInstrumentor().instrument()
except Exception:
    pass
MAP_PAGE = Path(__file__).parent / "static" / "index.html"


@app.middleware("http")
async def observability_middleware(request: Request, call_next: Any) -> Response:
    started = time.monotonic()
    response = await call_next(request)
    duration = time.monotonic() - started
    route = request.scope.get("route")
    path_template = route.path if route is not None else request.url.path
    HTTP_REQUESTS_TOTAL.labels(
        method=request.method,
        path=path_template,
        status_code=str(response.status_code),
    ).inc()
    HTTP_REQUEST_DURATION_SECONDS.labels(
        method=request.method,
        path=path_template,
    ).observe(duration)
    if path_template not in ("/healthz", "/metrics"):
        logger.info(
            "http request completed",
            extra={
                "method": request.method,
                "path": path_template,
                "status_code": response.status_code,
                "duration_ms": round(duration * 1000, 3),
            },
        )
    return response


@app.get("/", include_in_schema=False)
@app.get("/map", include_in_schema=False)
def map_page() -> FileResponse:
    return FileResponse(MAP_PAGE, media_type="text/html")


class ClusteringRunRequest(BaseModel):
    method: Literal["connected_components", "bounded_diameter"]
    max_distance_m: float = Field(gt=0, allow_inf_nan=False)
    max_time_delta_seconds: float = Field(gt=0, allow_inf_nan=False)
    dataset_id: UUID | None = None


_POOLS: dict[str, ConnectionPool] = {}
_POOL_LOCK = threading.Lock()


def _get_pool(database_url: str) -> ConnectionPool:
    pool = _POOLS.get(database_url)
    if pool is None:
        with _POOL_LOCK:
            pool = _POOLS.get(database_url)
            if pool is None:
                pool = ConnectionPool(
                    conninfo=database_url,
                    min_size=int(os.environ.get("WILDFIREWATCH_DB_POOL_MIN", "2")),
                    max_size=int(os.environ.get("WILDFIREWATCH_DB_POOL_MAX", "20")),
                    timeout=10.0,
                    kwargs={"row_factory": dict_row},
                    open=True,
                )
                _POOLS[database_url] = pool
    return pool


@contextmanager
def database_connection() -> Iterator[Any]:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise HTTPException(status_code=503, detail="database unavailable")
    try:
        with _get_pool(database_url).connection() as connection:
            yield connection
    except (psycopg.Error, TimeoutError):
        # Driver exceptions can include connection details; return only a safe message.
        raise HTTPException(status_code=503, detail="database unavailable") from None


def parse_bbox(value: str | None) -> tuple[float, float, float, float] | None:
    if value is None:
        return None
    try:
        parts = tuple(float(part.strip()) for part in value.split(","))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="bbox must be west,south,east,north in EPSG:4326") from None
    if len(parts) != 4:
        raise HTTPException(status_code=422, detail="bbox must be west,south,east,north in EPSG:4326")
    west, south, east, north = parts
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(status_code=422, detail="bbox coordinates are outside valid EPSG:4326 bounds")
    return west, south, east, north


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    with database_connection() as connection:
        connection.execute("SELECT 1")
    return {"status": "ok", "database": "ok"}


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, str]:
    """Liveness probe: process is responsive."""
    return {"status": "ok"}


@app.get("/readyz", tags=["health"])
def readyz() -> dict[str, str]:
    """Readiness probe: Postgres, PostGIS extension, and job table are reachable."""
    with database_connection() as connection:
        row = connection.execute(
            "SELECT PostGIS_Version() AS postgis_version"
        ).fetchone()
        connection.execute("SELECT 1 FROM clustering_jobs LIMIT 1")
    return {
        "status": "ready",
        "database": "ok",
        "postgis": str(row["postgis_version"]) if row else "unknown",
    }


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    """Prometheus scrape endpoint with live queue and DLQ gauges."""
    if os.environ.get("DATABASE_URL"):
        try:
            with database_connection() as connection:
                refresh_queue_metrics(connection)
        except HTTPException:
            pass
    body, content_type = render_prometheus_metrics()
    return Response(content=body, media_type=content_type)


@app.get("/detections", tags=["data"])
def list_detections(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    bbox: str | None = Query(default=None, description="west,south,east,north in EPSG:4326"),
) -> list[dict[str, Any]]:
    bounds = parse_bbox(bbox)
    where = ""
    parameters: list[Any] = []
    if bounds:
        where = "WHERE ST_Intersects(geom, ST_MakeEnvelope(%s, %s, %s, %s, 4326))"
        parameters.extend(bounds)
    parameters.extend((limit, offset))
    query = f"""
        SELECT detection_hash, acquired_at, acq_date, acq_time_hhmm,
               latitude, longitude, bright_ti4, scan, track, satellite,
               instrument, confidence, version, bright_ti5, frp, daynight,
               raw_properties, ST_AsGeoJSON(geom)::json AS geometry
        FROM firms_detections
        {where}
        ORDER BY acquired_at DESC, detection_hash
        LIMIT %s OFFSET %s
    """
    with database_connection() as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [dict(row) for row in rows]


@app.get("/perimeters", tags=["data"])
def list_perimeters(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    bbox: str | None = Query(default=None, description="west,south,east,north in EPSG:4326"),
) -> list[dict[str, Any]]:
    bounds = parse_bbox(bbox)
    where = ""
    parameters: list[Any] = []
    if bounds:
        where = """WHERE ST_Intersects(
            geom, ST_Transform(ST_MakeEnvelope(%s, %s, %s, %s, 4326), 3857)
        )"""
        parameters.extend(bounds)
    parameters.extend((limit, offset))
    query = f"""
        SELECT global_id, objectid, fire_year, state, agency, unit_id,
               fire_name, incident_num, irwin_id, alarm_date, containment_date,
               cause, collection_method, objective, gis_acres, comments,
               complex_name, complex_id, fire_num, decades, shape_area,
               shape_length, raw_properties,
               ST_AsGeoJSON(ST_Transform(geom, 4326))::json AS geometry
        FROM calfire_perimeters
        {where}
        ORDER BY fire_year DESC NULLS LAST, global_id
        LIMIT %s OFFSET %s
    """
    with database_connection() as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [dict(row) for row in rows]


@app.post("/clustering/runs", status_code=status.HTTP_202_ACCEPTED, tags=["clustering"])
def create_clustering_run(
    request: ClusteringRunRequest,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=200),
) -> dict[str, Any]:
    try:
        with database_connection() as connection:
            if request.dataset_id is not None:
                dataset = connection.execute(
                    "SELECT 1 FROM benchmark_datasets WHERE dataset_id = %s",
                    (request.dataset_id,),
                ).fetchone()
                if dataset is None:
                    raise HTTPException(status_code=404, detail="benchmark dataset not found")
            job, created = enqueue_clustering_job(
                connection,
                idempotency_key=idempotency_key,
                method=request.method,
                max_distance_m=request.max_distance_m,
                max_time_delta_seconds=request.max_time_delta_seconds,
                dataset_id=request.dataset_id,
            )
    except IdempotencyConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "method": job["method"],
        "dataset_id": job["dataset_id"],
        "max_distance_m": job["max_distance_m"],
        "max_time_delta_seconds": job["max_time_delta_seconds"],
        "algorithm_version": job["algorithm_version"],
        "created_at": job["created_at"],
        "attempts": job["attempts"],
        "max_attempts": job["max_attempts"],
        "duplicate_submission": not created,
    }


@app.get("/clustering/runs/{run_id}", tags=["clustering"])
def get_clustering_run(run_id: UUID) -> dict[str, Any]:
    with database_connection() as connection:
        job = connection.execute(
            """SELECT job_id, dataset_id, method, max_distance_m, max_time_delta_seconds,
                      algorithm_version, status, attempts, max_attempts, created_at,
                      started_at, finished_at, next_attempt_at, dead_lettered_at,
                      replayed_count, last_error
               FROM clustering_jobs WHERE job_id = %s""",
            (run_id,),
        ).fetchone()
        if job is None:
            # Keep retrieval compatible with synchronous runs created before the job queue.
            legacy_run = connection.execute(
                """SELECT run_id, method, max_distance_m, max_time_delta_seconds,
                      algorithm_version, created_at, detection_count, group_count, singleton_count
                   FROM clustering_runs WHERE run_id = %s""",
                (run_id,),
            ).fetchone()
            if legacy_run is None:
                raise HTTPException(status_code=404, detail="clustering job not found")
            groups = connection.execute(
                """SELECT candidate_id, detection_count, start_time, end_time,
                          west, south, east, north, detection_hashes
                   FROM candidate_groups WHERE run_id = %s
                   ORDER BY start_time, candidate_id""",
                (run_id,),
            ).fetchall()
            job = None
            run = legacy_run
        else:
            run = None
            if job["status"] == "succeeded":
                run = connection.execute(
                    """SELECT run_id, method, max_distance_m, max_time_delta_seconds,
                              algorithm_version, created_at, detection_count, group_count, singleton_count
                       FROM clustering_runs WHERE run_id = %s""",
                    (run_id,),
                ).fetchone()
            groups = []
            if run is not None:
                groups = connection.execute(
                    """SELECT candidate_id, detection_count, start_time, end_time,
                              west, south, east, north, detection_hashes
                       FROM candidate_groups WHERE run_id = %s
                       ORDER BY start_time, candidate_id""",
                    (run_id,),
                ).fetchall()
    candidate_groups = [{
        "candidate_id": group["candidate_id"],
        "detection_count": group["detection_count"],
        "start_time": group["start_time"],
        "end_time": group["end_time"],
        "time_span_seconds": (group["end_time"] - group["start_time"]).total_seconds(),
        "geographic_bounds": {
            "west": group["west"], "south": group["south"],
            "east": group["east"], "north": group["north"],
        },
        "detection_hashes": group["detection_hashes"],
    } for group in groups]
    return {
        "job": ({
            "job_id": job["job_id"],
            "status": job["status"],
            "method": job["method"],
            "dataset_id": job["dataset_id"],
            "max_distance_m": job["max_distance_m"],
            "max_time_delta_seconds": job["max_time_delta_seconds"],
            "algorithm_version": job["algorithm_version"],
            "created_at": job["created_at"],
            "started_at": job["started_at"],
            "finished_at": job["finished_at"],
            "attempts": job["attempts"],
            "max_attempts": job["max_attempts"],
            "next_attempt_at": job.get("next_attempt_at"),
            "dead_lettered_at": job.get("dead_lettered_at"),
            "replayed_count": job.get("replayed_count", 0),
            "last_error": job["last_error"],
        } if job is not None else None),
        "run": dict(run) if run is not None else None,
        "candidate_groups": candidate_groups,
        "validated_incident_identity": False,
    }


@app.get("/clustering/dlq", tags=["clustering"])
def get_clustering_dlq(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    with database_connection() as connection:
        return list_dlq_jobs(connection, limit=limit, offset=offset)


@app.post("/clustering/dlq/{job_id}/replay", tags=["clustering"])
def post_replay_dlq_job(job_id: UUID) -> dict[str, Any]:
    with database_connection() as connection:
        job, outcome = replay_dlq_job(connection, job_id=job_id)
    if outcome == "not_found" or job is None:
        raise HTTPException(status_code=404, detail="clustering job not found")
    if outcome == "already_succeeded":
        return {"job_id": job["job_id"], "status": "succeeded", "already_succeeded": True}
    if outcome == "not_dead_lettered":
        raise HTTPException(status_code=409, detail=f"job is in status '{job['status']}' and cannot be replayed")
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "replayed_count": job["replayed_count"],
        "next_attempt_at": job["next_attempt_at"],
        "already_succeeded": False,
    }

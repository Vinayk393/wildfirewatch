"""Real PostGIS integration, failure-injection, DLQ, and Testcontainers checks."""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from testcontainers.postgres import PostgresContainer

import wildfirewatch.worker as worker_module
from wildfirewatch.clustering_queue import claim_next_job, recover_expired_jobs
from wildfirewatch.importer import load_records, parse_calfire_json, parse_firms_csv
from wildfirewatch.main import app
from wildfirewatch.worker import process_claimed_job

POSTGIS_IMAGE = "postgis/postgis:16-3.4"


@pytest.fixture(scope="session")
def postgis_url():
    """Use TEST_DATABASE_URL if provided, otherwise spin up a disposable PostGIS Testcontainer."""
    explicit_url = os.environ.get("TEST_DATABASE_URL")
    if explicit_url:
        assert psycopg.conninfo.conninfo_to_dict(explicit_url)["dbname"].endswith("_test"), (
            "disposable _test database required"
        )
        repo_root = Path(__file__).resolve().parents[2]
        cfg = Config(str(repo_root / "alembic.ini"))
        os.environ["DATABASE_URL"] = explicit_url
        command.upgrade(cfg, "head")
        yield explicit_url
        return

    with PostgresContainer(POSTGIS_IMAGE) as pg:
        url = pg.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
        repo_root = Path(__file__).resolve().parents[2]
        cfg = Config(str(repo_root / "alembic.ini"))
        os.environ["DATABASE_URL"] = url
        command.upgrade(cfg, "head")
        yield url


@pytest.fixture(autouse=True)
def database(postgis_url: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DATABASE_URL", postgis_url)
    with psycopg.connect(postgis_url, row_factory=dict_row) as db:
        db.execute(
            "TRUNCATE clustering_dlq, clustering_jobs, candidate_groups, clustering_runs, "
            "firms_detections, calfire_perimeters, benchmark_detections, benchmark_datasets CASCADE"
        )
    yield postgis_url


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, row_factory=dict_row)


def submit(key: str, distance: float = 1000.0):
    with TestClient(app) as client:
        return client.post(
            "/clustering/runs",
            headers={"Idempotency-Key": key},
            json={
                "method": "bounded_diameter",
                "max_distance_m": distance,
                "max_time_delta_seconds": 21600,
            },
        )


def test_import_rerun_and_completed_memberships(database: str) -> None:
    rows = parse_firms_csv(Path("tests/fixtures/detections.csv"))
    perimeters = parse_calfire_json(Path("tests/fixtures/perimeter.json"))
    with connect(database) as db:
        assert load_records(db, rows, perimeters).detections_inserted == 3
        assert load_records(db, rows, perimeters).detections_inserted == 0
    with connect(database) as db:
        geometry = db.execute(
            "SELECT ST_SRID(geom) AS srid, ST_GeometryType(geom) AS kind, ST_IsValid(geom) AS valid "
            "FROM calfire_perimeters"
        ).fetchall()
        assert len(geometry) == 1 and geometry[0] == {
            "srid": 3857,
            "kind": "ST_MultiPolygon",
            "valid": True,
        }
    job = submit(str(uuid4())).json()
    with connect(database) as db:
        abandoned = claim_next_job(db, worker_id="abandoned")
    with connect(database) as db:
        db.execute(
            "UPDATE clustering_jobs SET lease_expires_at = clock_timestamp() - interval '1 second' "
            "WHERE job_id = %s",
            (abandoned["job_id"],),
        )
        # Bypass backoff window for deterministic immediate reclaim in this test
        db.execute("UPDATE clustering_jobs SET next_attempt_at = clock_timestamp()")
    with connect(database) as db:
        # First let recover_expired_jobs run inside claim_next_job, then clear backoff if needed
        requeued, _ = recover_expired_jobs(db)
        assert requeued == 1
        db.execute("UPDATE clustering_jobs SET next_attempt_at = clock_timestamp()")
    with connect(database) as db:
        claimed = claim_next_job(db, worker_id="test")
    assert claimed is not None
    assert claimed["attempts"] == 2
    assert process_claimed_job(claimed, worker_id="test")
    with TestClient(app) as client:
        result = client.get("/clustering/runs/" + job["job_id"]).json()
    assert result["job"]["status"] == "succeeded"
    assert result["run"]["detection_count"] == 3
    hashes = [h for g in result["candidate_groups"] for h in g["detection_hashes"]]
    assert len(hashes) == len(set(hashes)) == 3
    assert set(hashes) == {r["detection_hash"] for r in rows}
    assert sum(g["detection_count"] for g in result["candidate_groups"]) == 3
    assert result["run"]["group_count"] == len(result["candidate_groups"])


def test_concurrent_matching_keys_and_conflict(database: str) -> None:
    key = str(uuid4())
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: submit(key), range(2)))
    assert [r.status_code for r in results] == [202, 202]
    assert len({r.json()["job_id"] for r in results}) == 1
    assert sorted(r.json()["duplicate_submission"] for r in results) == [False, True]
    assert submit(key, 2000).status_code == 409
    with connect(database) as db:
        assert db.execute("SELECT count(*) AS n FROM clustering_jobs").fetchone()["n"] == 1


def test_abandoned_claim_moves_to_dlq_after_retry_cap(database: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WILDFIREWATCH_BACKOFF_BASE_SECONDS", "0.0")
    monkeypatch.setenv("WILDFIREWATCH_BACKOFF_JITTER_RATIO", "0.0")
    job = submit(str(uuid4())).json()
    with connect(database) as db:
        first = claim_next_job(db, worker_id="stopped")
    with connect(database) as db:
        db.execute("UPDATE clustering_jobs SET lease_expires_at = clock_timestamp() - interval '1 second'")
    with connect(database) as db:
        second = claim_next_job(db, worker_id="restarted")
    assert first is not None and second is not None
    assert first["job_id"] == second["job_id"] and second["attempts"] == 2
    assert not process_claimed_job(first, worker_id="stopped")
    with connect(database) as db:
        db.execute("UPDATE clustering_jobs SET lease_expires_at = clock_timestamp() - interval '1 second'")
    with connect(database) as db:
        third = claim_next_job(db, worker_id="third")
    assert third is not None and third["attempts"] == 3
    with connect(database) as db:
        db.execute("UPDATE clustering_jobs SET lease_expires_at = clock_timestamp() - interval '1 second'")
        assert recover_expired_jobs(db) == (0, 1)
        assert claim_next_job(db, worker_id="fourth") is None
    with TestClient(app) as client:
        assert client.get("/clustering/runs/" + job["job_id"]).json()["job"]["status"] == "dead_lettered"
        dlq = client.get("/clustering/dlq").json()
        assert len(dlq) == 1 and dlq[0]["job_id"] == job["job_id"]


def test_skip_locked_claims_are_distinct(database: str) -> None:
    submit(str(uuid4()))
    submit(str(uuid4()))
    with connect(database) as first, connect(database) as second:
        a = claim_next_job(first, worker_id="a")
        b = claim_next_job(second, worker_id="b")
        assert a is not None and b is not None
        assert a["job_id"] != b["job_id"]


def test_failure_injection_backoff_dlq_and_zero_duplicate_replay(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inject transient PostGIS/feed timeouts -> verify backoff, DLQ, replay, and zero duplicates."""
    monkeypatch.setenv("WILDFIREWATCH_BACKOFF_BASE_SECONDS", "0.2")
    monkeypatch.setenv("WILDFIREWATCH_BACKOFF_JITTER_RATIO", "0.1")

    rows = parse_firms_csv(Path("tests/fixtures/detections.csv"))
    with connect(database) as db:
        load_records(db, rows, [])

    job_id = UUID(submit(str(uuid4())).json()["job_id"])

    # Inject processing failure for 3 attempts -> should enter DLQ
    original_run_clustering = worker_module.run_clustering

    def failing_clustering(*args, **kwargs):
        raise TimeoutError("simulated PostGIS timeout")

    monkeypatch.setattr(worker_module, "run_clustering", failing_clustering)

    for expected_attempt in (1, 2, 3):
        with connect(database) as db:
            claimed = claim_next_job(db, worker_id=f"w-{expected_attempt}")
        assert claimed is not None
        assert claimed["attempts"] == expected_attempt
        assert process_claimed_job(claimed, worker_id=f"w-{expected_attempt}")
        if expected_attempt < 3:
            # Immediately after failure, next_attempt_at is in the future (backoff active)
            with connect(database) as db:
                assert claim_next_job(db, worker_id="too-early") is None
            time.sleep(0.2 * (2 ** (expected_attempt - 1)) * 1.15)

    with TestClient(app) as client:
        status_after_3 = client.get(f"/clustering/runs/{job_id}").json()["job"]
        assert status_after_3["status"] == "dead_lettered"
        assert status_after_3["attempts"] == 3
        assert "TimeoutError" in status_after_3["last_error"]

        dlq_items = client.get("/clustering/dlq").json()
        assert len(dlq_items) == 1 and dlq_items[0]["job_id"] == str(job_id)

        # Restore healthy clustering and replay from DLQ
        monkeypatch.setattr(worker_module, "run_clustering", original_run_clustering)
        replay_resp = client.post(f"/clustering/dlq/{job_id}/replay")
        assert replay_resp.status_code == 200
        assert replay_resp.json()["status"] == "queued"
        assert replay_resp.json()["replayed_count"] == 1

    recovery_start = time.monotonic()
    with connect(database) as db:
        reclaimed = claim_next_job(db, worker_id="recovery-worker")
    assert reclaimed is not None
    assert process_claimed_job(reclaimed, worker_id="recovery-worker")
    recovery_elapsed = time.monotonic() - recovery_start
    assert recovery_elapsed < 5.0

    with TestClient(app) as client:
        final = client.get(f"/clustering/runs/{job_id}").json()
        assert final["job"]["status"] == "succeeded"
        assert final["run"]["detection_count"] == 3
        # Duplicate replay of an already-succeeded job must not re-run or duplicate
        dup_replay = client.post(f"/clustering/dlq/{job_id}/replay")
        assert dup_replay.status_code == 200
        assert dup_replay.json()["already_succeeded"] is True

    with connect(database) as db:
        run_count = db.execute(
            "SELECT count(*) AS n FROM clustering_runs WHERE run_id = %s", (job_id,)
        ).fetchone()["n"]
        assert run_count == 1


def test_readyz_and_prometheus_metrics_against_postgis(database: str) -> None:
    submit(str(uuid4()))
    with TestClient(app) as client:
        rz = client.get("/readyz")
        assert rz.status_code == 200
        body = rz.json()
        assert body["status"] == "ready"
        assert body["database"] == "ok"

        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert 'wildfirewatch_queue_depth{status="queued"} 1.0' in metrics.text
        assert "wildfirewatch_dlq_depth 0.0" in metrics.text

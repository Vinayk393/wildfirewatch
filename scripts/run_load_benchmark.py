"""Run headless Locust load tests at 50, 200, and 500 concurrent users against live FastAPI + PostGIS + 4 workers."""

from __future__ import annotations

import csv
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psycopg
from alembic import command
from alembic.config import Config
from psycopg.rows import dict_row
from testcontainers.postgres import PostgresContainer

from wildfirewatch.importer import load_records, parse_firms_csv

POSTGIS_IMAGE = "postgis/postgis:16-3.4"
CONCURRENCY_LEVELS = (50, 200, 500)
DURATION_SECONDS = 10
WORKER_COUNT = 4


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_ready(base_url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{base_url}/readyz", timeout=2.0)
            if resp.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError("API did not become ready in time")


def _parse_locust_stats(stats_csv: Path) -> dict[str, float | int]:
    with stats_csv.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            if row["Name"] == "Aggregated":
                return {
                    "request_count": int(row["Request Count"]),
                    "failure_count": int(row["Failure Count"]),
                    "p50_ms": float(row["50%"]),
                    "p95_ms": float(row["95%"]),
                    "p99_ms": float(row["99%"]),
                    "avg_ms": round(float(row["Average Response Time"]), 2),
                    "throughput_rps": round(float(row["Requests/s"]), 2),
                }
    raise RuntimeError(f"Aggregated row not found in {stats_csv}")


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    alembic_cfg = Config(str(repo_root / "alembic.ini"))
    python_bin = sys.executable

    with PostgresContainer(POSTGIS_IMAGE) as pg:
        db_url = pg.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
        env = os.environ.copy()
        env["DATABASE_URL"] = db_url
        env["LOG_LEVEL"] = "WARNING"
        os.environ["DATABASE_URL"] = db_url

        command.upgrade(alembic_cfg, "head")
        rows = parse_firms_csv(repo_root / "tests" / "fixtures" / "detections.csv")
        with psycopg.connect(db_url, row_factory=dict_row) as conn:
            load_records(conn, rows, [])

        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"
        api_proc = subprocess.Popen(
            [
                python_bin,
                "-m",
                "uvicorn",
                "wildfirewatch.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                "2",
                "--log-level",
                "warning",
            ],
            cwd=str(repo_root),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        worker_procs = [
            subprocess.Popen(
                [
                    python_bin,
                    "-m",
                    "scripts.worker",
                    "--poll-seconds",
                    "0.05",
                    "--worker-id",
                    f"load-worker-{idx}",
                ],
                cwd=str(repo_root),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for idx in range(WORKER_COUNT)
        ]

        results = []
        try:
            _wait_for_ready(base_url)
            with tempfile.TemporaryDirectory() as tmpdir:
                for concurrency in CONCURRENCY_LEVELS:
                    with psycopg.connect(db_url, row_factory=dict_row) as conn:
                        conn.execute(
                            "TRUNCATE clustering_dlq, clustering_jobs, candidate_groups, clustering_runs CASCADE"
                        )
                    prefix = Path(tmpdir) / f"run_{concurrency}"
                    spawn_rate = max(10, concurrency // 2)
                    cmd = [
                        python_bin,
                        "-m",
                        "locust",
                        "-f",
                        str(repo_root / "scripts" / "locustfile.py"),
                        "--headless",
                        "--host",
                        base_url,
                        "-u",
                        str(concurrency),
                        "-r",
                        str(spawn_rate),
                        "-t",
                        f"{DURATION_SECONDS}s",
                        "--csv",
                        str(prefix),
                        "--only-summary",
                    ]
                    proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True)
                    if proc.returncode not in (0, 1):
                        raise RuntimeError(f"Locust failed ({proc.returncode}): {proc.stderr}")
                    stats = _parse_locust_stats(Path(f"{prefix}_stats.csv"))

                    # Give workers a brief window to drain or inspect claim state
                    time.sleep(2.0)
                    with psycopg.connect(db_url, row_factory=dict_row) as conn:
                        job_counts = conn.execute(
                            "SELECT status, count(*) AS n FROM clustering_jobs GROUP BY status"
                        ).fetchall()
                        status_map = {r["status"]: int(r["n"]) for r in job_counts}
                        dup_runs = conn.execute(
                            "SELECT count(*) AS n FROM (SELECT run_id FROM clustering_runs GROUP BY run_id HAVING count(*) > 1) d"
                        ).fetchone()["n"]

                    results.append({
                        "concurrency": concurrency,
                        "duration_seconds": DURATION_SECONDS,
                        **stats,
                        "jobs_by_status": status_map,
                        "duplicate_runs": int(dup_runs),
                    })
        finally:
            for p in [api_proc, *worker_procs]:
                p.terminate()
            for p in [api_proc, *worker_procs]:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

        report = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "postgis_image": POSTGIS_IMAGE,
            "api_workers": 2,
            "clustering_workers": WORKER_COUNT,
            "claim_mechanism": "SELECT ... FOR UPDATE SKIP LOCKED",
            "results": results,
        }
        out_dir = repo_root / "docs" / "benchmarks"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "load-test-2026-12-13.json").write_text(json.dumps(report, indent=2))
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

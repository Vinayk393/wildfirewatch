"""Locust load test for WildfireWatch async clustering job submission."""

from __future__ import annotations

from uuid import uuid4

from locust import HttpUser, task


class ClusteringSubmissionUser(HttpUser):
    """Submit unique idempotent clustering jobs as fast as possible."""

    @task
    def submit_clustering_job(self) -> None:
        self.client.post(
            "/clustering/runs",
            headers={"Idempotency-Key": str(uuid4())},
            json={
                "method": "bounded_diameter",
                "max_distance_m": 1000.0,
                "max_time_delta_seconds": 21600.0,
            },
            name="POST /clustering/runs",
        )

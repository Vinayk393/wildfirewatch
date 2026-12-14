<p align="center">
  <img src="docs/assets/hero-banner.png" alt="WildfireWatch — Geospatial Clustering & Async Job Service" width="100%" />
</p>

**A geospatial wildfire clustering and idempotent async job service over NASA FIRMS and CAL FIRE data, powered by FastAPI, PostGIS, and `SKIP LOCKED` workers.**

[**Public Demo →**](https://wildfirewatch-web-preview.vercel.app/) · [Methodology](docs/METHODOLOGY.md) · [PostGIS Query Plans](docs/benchmarks/query-plans.md) · [Load Test Report](docs/benchmarks/load-test-2026-12-13.md)

- **Bounded Spatial Clustering:** Compares connected components (`6` groups on HUGHES) against `<1,000 m` bounded-diameter clustering (`78` groups on HUGHES) across `9` threshold combinations (`18` total comparisons).
- **100k-Row PostGIS Indexing:** `EXPLAIN ANALYZE` cuts `ST_DWithin` from `1,845.18 ms` to `3.60 ms` (`firms_detections_geog_gix`) and `6h + 5km` windowing from `209.29 ms` to `0.71 ms`.
- **Reliable Async Queue:** `405.65`–`507.02 jobs/s` under 200/500-VU Locust load (`0` failures, `0` duplicate runs) with `409` idempotency conflicts, exponential backoff + jitter, and DLQ replay.

---

## Saved-Run Map Comparison (HUGHES, 1 km / 6 h)

<p align="center">
  <img src="docs/wildfirewatch-saved-run-demo.gif" alt="HUGHES map: switching clustering methods and inspecting selected candidate groups" width="100%" />
</p>
<p align="center"><em>HUGHES 370-detection sample (`1 km / 6 h`): switching between connected components (`6` groups) and bounded diameter (`78` groups, inspecting a `14`-detection group).</em></p>

> **Caveat:** Research prototype. Candidate groups are unvalidated satellite detection clusters, **not confirmed ignitions**, and are not for emergency decisions.

---

## Clustering Comparison & PostGIS Indexing

<p align="center">
  <img src="docs/assets/clustering-chart.png" alt="WildfireWatch clustering comparison and PostGIS 100k-row indexing chart" width="100%" />
</p>

<details>
<summary>Full verified behavior &amp; Testcontainers checks</summary>

| Check | Observed result |
|---|---|
| Sample imports | 82 recent + 370 HUGHES = 452 detections; 8 perimeter records |
| HUGHES, 1 km / 6 h | Connected components: 6 groups, 4 singletons; bounded diameter: 78 groups, 17 singletons |
| Mixed, 1 km / 6 h | Connected components: 74 groups, 60 singletons; bounded diameter: 146 groups, 73 singletons |
| Idempotency & `409` | Matching key returns same job ID; changed payload returns `HTTP 409` |
| Worker recovery / DLQ | `SELECT ... FOR UPDATE SKIP LOCKED`, exponential backoff + jitter, `clustering_dlq` replay |
| Real PostGIS checks | 6 Testcontainers PostGIS integration tests passing |
| Locust load test | 50 / 200 / 500 VUs: `276.86 / 507.02 / 405.65 jobs/s`, p95 `450 / 550 / 1700 ms`, `0` failures |

</details>

---

## Architecture & Quick Start

```mermaid
flowchart LR
  Raw[Ignored raw samples] --> Import[Python importer]
  Import --> DB[(Postgres / PostGIS)]
  API[FastAPI] --> DB
  Worker[Polling worker] --> DB
  Export[Python saved-run exporter] --> DB
  Export --> Static[Curated JSON + HTML/CSS/JS]
  Static --> Vercel[Static Vercel preview]
```

```sh
# Static preview (no Docker or API keys needed)
python3 -m http.server 8766 --directory web-preview

# Full local API, worker & PostGIS stack
cp .env.example .env
docker compose up --build -d
curl http://localhost:8000/health
```

```sh
# Unit & PostGIS Testcontainers tests
python -m pip install -e '.[test]'
pytest tests --ignore=tests/integration
pytest tests/integration -v
```

See [DATA_SOURCES.md](DATA_SOURCES.md) and [docs/METHODOLOGY.md](docs/METHODOLOGY.md) for data provenance and limitations.

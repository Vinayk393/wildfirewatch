# WildfireWatch — Geospatial Clustering & Job Service

Explore how satellite detections form experimental candidate groups across space and time. Python/FastAPI, Postgres/PostGIS and a polling worker power the local job service; a small HTML/CSS/JavaScript workspace presents saved runs without a hosted database.

[Public demo](https://wildfirewatch-web-preview.vercel.app/) · [Repository](https://github.com/Vinayk393/wildfirewatch)

The public demo defaults to the HUGHES historical sample and compares two saved methods at matching thresholds.

![HUGHES map: switching clustering methods and inspecting selected candidate groups](docs/wildfirewatch-saved-run-demo.gif)

The demo shows the 370-detection HUGHES sample at 1 km / 6 h: connected components (6 candidate groups), selected-group details, then bounded diameter (78 candidate groups) and a fitted 14-detection group.

Research prototype. Candidate groups are unvalidated. Not for emergency decisions.

## Architecture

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

## Verified behavior

| Check | Observed result |
|---|---|
| Sample imports | 82 recent + 370 HUGHES = 452 detections; 8 perimeter records |
| Import replay | Zero new detections; GlobalID perimeter upserts |
| HUGHES, 1 km / 6 h | Connected components: 6 groups, 4 singletons; bounded diameter: 78 groups, 17 singletons |
| Mixed, 1 km / 6 h | Connected components: 74 groups, 60 singletons; bounded diameter: 146 groups, 73 singletons |
| Concurrent matching idempotency keys | One job; equivalent replay returns the same ID |
| Changed request under same key | HTTP 409; no extra job |
| Worker recovery / cap | Expired ownership is recovered with exponential backoff + jitter; three exhausted attempts move to `clustering_dlq` (`dead_lettered`) and support zero-duplicate replay |
| Real database checks | 6 Testcontainers PostGIS checks: imports, `SELECT ... FOR UPDATE SKIP LOCKED` claims, idempotency, failure-injection backoff, DLQ replay, `/readyz`, `/metrics` |
| Spatial & queue indexing | `EXPLAIN ANALYZE` on 100k spatial rows: `ST_DWithin` 1845.18 ms → 3.60 ms (`firms_detections_geog_gix`), 6h+5km window 209.29 ms → 0.71 ms |
| Load testing (Locust) | 50/200/500 concurrent submissions (2 API workers + `psycopg_pool`, 4 `SKIP LOCKED` workers): 276.86 / 507.02 / 405.65 jobs/s, p95 450 / 550 / 1700 ms, 0 failures, 0 duplicate runs |

Counts describe the saved sample exports, not fresh statewide data. The mixed dataset spans unrelated dates; use HUGHES for the dated example. The evaluation grid is **9 threshold combinations per method; 18 comparisons total.**

## Quick start

Requirements: Docker Compose. No cloud services or API key are required to explore the static preview.

```sh
python3 -m http.server 8766 --directory web-preview
# Open http://localhost:8766
```

For the local API, worker and database:

```sh
cp .env.example .env
# Optional: enter your own FIRMS_MAP_KEY locally for source downloads.
docker compose up --build -d
curl http://localhost:8000/health
```

Raw samples are excluded from Git. Obtain them with the source-fetch commands in [methodology](docs/METHODOLOGY.md), then import explicit paths:

```sh
docker compose exec -T api python -m scripts.import_data \
  --firms data/raw/firms/firms_viirs_noaa20_nrt_2026-11-27_2026-11-29.csv \
  --calfire data/raw/calfire/calfire_fire_perimeters_varied_sample_2026-11-29.json
docker compose exec -T api python -m scripts.import_data \
  --firms data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv \
  --calfire data/raw/calfire/calfire_fire_perimeters_varied_sample_2026-11-29.json
```

The default worker starts with Compose and polls every two seconds. API docs: http://localhost:8000/docs; local saved-run map: http://localhost:8000/map. See methodology for job submission, retrieval and original exporter commands. `scripts.export_portfolio` additionally saves both methods on HUGHES and mixed data with matching 1 km / 6 h thresholds. It requires the audited 452 observations, a local API and `DATABASE_URL`; it creates completed saved runs in Postgres and curated display JSON.

## Reliability checks

```sh
python -m pip install -e '.[test]'
pytest tests --ignore=tests/integration
# Uses PostGIS Testcontainers automatically when Docker is available (or set TEST_DATABASE_URL).
pytest tests/integration -v
```

Integration tests truncate only the explicitly configured disposable `_test` database. Fixtures contain three artificial detections; they are labeled test data. GitHub Actions runs unit tests and real PostGIS integration checks as separate jobs. Database doubles are not evidence of PostgreSQL locking behavior.

## Evidence and limitations

- [Data-source audit and timestamp / CRS meanings](DATA_SOURCES.md)
- [Clustering methodology, queue behavior and detailed commands](docs/METHODOLOGY.md)
- [Historical and repeated benchmark evidence](docs/benchmarks/README.md)
- [PostGIS 100k-row EXPLAIN ANALYZE query plans](docs/benchmarks/query-plans.md)
- [Locust 50/200/500 concurrency load test report](docs/benchmarks/load-test-2026-12-13.md)
- [Saved-run catalog with IDs and checksums](web-preview/catalog.json)
- [California boundary source, usage terms and checksum](web-preview/assets/PROVENANCE.json)

Connected components permits single-link chains. Bounded diameter uses deterministic greedy acquisition-time/hash ordering, so changing the order can change its partition. Final-perimeter overlap is a spatial comparison; it does not validate group identity or prove one method is more accurate. Satellite detections are not confirmed ignitions. The samples are small and purposive, with incomplete temporal coverage. Display points are rounded, outlines simplified, and historical source services can revise their records. No emergency, accuracy or general performance claims are made.

Keep `.env`, source downloads and generated outputs ignored. The tracked preview contains curated derived display data and public boundary provenance. Deployment root remains `web-preview`; production deploys the reviewed static workspace.

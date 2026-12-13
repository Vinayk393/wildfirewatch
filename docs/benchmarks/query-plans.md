# PostGIS & Queue Query Plans (`EXPLAIN ANALYZE`)

Captured against `postgis/postgis:16-3.4` via `python -m scripts.explain_analyze` (full raw plans in [`query-plans.json`](query-plans.json)).

## Dataset & Conditions
- `firms_detections`: **100,000** synthetic spatial rows across California bounds.
- `clustering_jobs`: **10,000** rows (9,950 `succeeded`, 50 `queued`).
- Baseline: Alembic `0001_initial_schema` (only `GIST (geom)` in EPSG:4326, `acquired_at DESC`, and `clustering_jobs_queue_idx (status, created_at, job_id)`).
- Upgraded: Alembic `0002_indexes_backoff_dlq` adding:
  - `firms_detections_geog_gix`: `USING GIST ((geom::geography))`
  - `firms_detections_acquired_at_hash_idx`: `(acquired_at, detection_hash)`
  - `clustering_jobs_claim_idx`: partial index `(next_attempt_at, created_at, job_id) WHERE status = 'queued'`

## Before vs. After Summary

| Query | Before Plan | Before Exec (ms) | After Plan | After Exec (ms) | Buffer Reduction |
|---|---|---:|---|---:|---:|
| `ST_DWithin` 5 km (100k rows) | `Parallel Seq Scan` | 1845.177 | `Index Scan using firms_detections_geog_gix` | 3.597 | 3007 → 28 shared buffers |
| Spatiotemporal 6h + 5 km (100k rows) | `Parallel Bitmap Heap Scan` + `Sort` | 209.286 | `Index Scan using firms_detections_geog_gix` | 0.713 | 243 → 4 shared buffers |
| Worker `FOR UPDATE SKIP LOCKED` claim (10k jobs) | `Index Scan` + `Sort` | 1.906 | `Index Scan using clustering_jobs_claim_idx` (no sort) | 1.639 | 5 → 3 buffers |

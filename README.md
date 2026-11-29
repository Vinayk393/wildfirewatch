# WildfireWatch

WildfireWatch is a zero-cost, local-first portfolio prototype for exploring California wildfire activity with NASA FIRMS active-fire detections and historical CAL FIRE perimeters.

> **This is not an emergency alert system.** Data may be incomplete or delayed. Never use this prototype for evacuation, dispatch, or other life-safety decisions; consult official emergency services and CAL FIRE.

## Current vertical slice

- Imports the audited local FIRMS CSV and CAL FIRE ArcGIS JSON into Postgres/PostGIS.
- Preserves source attributes in `raw_properties` and source filenames for traceability.
- Deduplicates FIRMS observations by SHA-256 of the complete normalized observation. The sample does not establish a durable FIRMS source ID.
- Identifies CAL FIRE perimeter records by `GlobalID`. This identifies a perimeter record, not a real-world fire incident.
- Exposes health, detection-list, and perimeter-list endpoints with pagination and optional bounding boxes, plus an explicit clustering-run operation and read-only run retrieval.
- Includes a configurable spatiotemporal grouping prototype. Its output is called **candidate incidents** and is not a confirmed incident identity.
- Does not implement recurring ingestion, alerting, or a dashboard.

## Local setup

Requirements: Python 3.12 and Docker Desktop (or Docker Engine) with Compose. The Compose setup runs PostGIS, FastAPI, and the clustering worker locally; no cloud or paid service is used by the app. Fetching source samples contacts NASA FIRMS and CAL FIRE, and the optional FIRMS fetch requires a free MAP_KEY.

Preserve any existing `.env`. For a new checkout, create it from the template only if it does not already exist:

```sh
test -f .env || cp .env.example .env
docker compose up --build -d
```

The `.env.example` contains placeholders only. Replace `FIRMS_MAP_KEY` with your free key to fetch NASA samples; Compose uses the Postgres password value consistently between the local database and API. `FIRMS_MAP_KEY` is not passed to the API container. Keep `.env` untracked.

### Recreate the local demo samples from a clean checkout

Downloaded source files are deliberately ignored by Git and are not included in a clone. Install the local Python package, create the local environment file, then fetch a time-bounded historical FIRMS sample and the selected CAL FIRE records:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
test -f .env || cp .env.example .env
# Add your free NASA FIRMS MAP_KEY to the ignored .env file before the next command.
.venv/bin/python -m scripts.fetch_historical_firms_sample
.venv/bin/python -m scripts.fetch_calfire_sample
```

The historical FIRMS fetch checks product availability and writes a key-free manifest. The CAL FIRE fetch saves the raw ArcGIS JSON response and a provenance manifest. Its selected service `OBJECTID` values reproduce the varied eight-record audit selection but are service row IDs and can change as the source is revised; inspect the returned sample and see [DATA_SOURCES.md](DATA_SOURCES.md) for its limitations. To also fetch a current three-day `VIIRS_NOAA20_NRT` sample, run `.venv/bin/python -m scripts.fetch_firms_sample`; its dates and row count change over time.

Start the app after fetching data:

```sh
docker compose up --build -d
docker compose ps
curl http://localhost:8000/health
```

The Compose file binds the API and database only to loopback. The app is a local demo, not a hosted service.

## Import the audited samples

Run the importer inside the API container after Compose reports the services running. The audited HUGHES response had 370 rows and the CAL FIRE sample has eight records; a future refetch can differ as source services revise data. Repeat the import to confirm idempotency:

```sh
docker compose exec -T api python -m scripts.import_data \
  --firms data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv \
  --calfire data/raw/calfire/calfire_fire_perimeters_varied_sample.json
docker compose exec -T api python -m scripts.import_data \
  --firms data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv \
  --calfire data/raw/calfire/calfire_fire_perimeters_varied_sample.json
```

The second invocation is an idempotency check. The current NRT fetch writes a date-stamped filename; to import it too, pass the generated `firms_viirs_noaa20_nrt_*.csv` path to the same importer. Current NRT dates and counts are expected to differ from the archived audit below.

The importer validates both complete files before opening the database transaction. FIRMS `acq_date` plus unpadded `acq_time` is parsed as a UTC timestamp. The detection hash is computed from canonicalized values for every CSV column, with numeric and time values normalized; exact source strings remain in `raw_properties`. Re-running skips already-seen FIRMS hashes and upserts CAL FIRE rows by `GlobalID`.

The source files are mounted read-only in the API container and excluded from Git and the Docker build context. The importer reads them without changing them. `.env`, API keys, downloaded datasets, manifests, and generated output are also excluded from Git.

In the prior populated workspace, the 82-row recent sample plus 370-row HUGHES sample yielded 452 detections and 8 perimeter records. Repeating those imports inserted 0 and skipped 82 and 370 detections. A clean checkout starts with an empty Postgres volume and imports whichever rows the source fetches return; the recorded 452 count is not a clean-checkout expectation. These small purposive samples are not representative of statewide fire activity.

## Database and geometry

The importer creates the schema on first run:

- `firms_detections`: typed source fields, full `raw_properties` JSONB, SHA-256 primary key, and point geometry in EPSG:4326.
- `calfire_perimeters`: typed source fields, full `raw_properties` JSONB, `GlobalID` primary key, and `MultiPolygon` geometry in EPSG:3857.
- `clustering_jobs`: queued request parameters, idempotency key, state, attempt count, lease, and safe failure summary.
- `clustering_runs` and `candidate_groups`: completed-run parameters/version/counts plus reproducible member hashes, time spans, and WGS84 bounds. A successful job uses its job UUID as the run UUID.

CAL FIRE’s ArcGIS response reports `wkid: 102100` and `latestWkid: 3857`. These identify Web Mercator coordinates; the importer stores those existing coordinates with SRID 3857 and does not reinterpret them as longitude/latitude. API perimeter GeoJSON is transformed to EPSG:4326 for responses.

## API

The API is available at <http://localhost:8000>; interactive docs are at <http://localhost:8000/docs>.

The local saved-run map is at <http://localhost:8000/> (also `/map`). Paste a completed job/run ID, or open `/?run_id=<job_id>`. It uses the existing read APIs, shows candidate groups in distinct colors, ungrouped detections in gray, and CAL FIRE perimeters as a separate outline layer. The map is a local SVG projection with no map tiles, CDN assets, or external services.

## Static public demo

[`web-preview/`](web-preview/) is a separate static map app for sharing one completed run. It loads only the adjacent [`candidate-run.json`](web-preview/candidate-run.json), so the deployed preview does not need FastAPI, the worker, or PostGIS. The export retains the run summary, colored candidate-group membership, rounded display coordinates, and simplified CAL FIRE outlines. It omits detection hashes, individual acquisition timestamps, and raw source properties. The preview still labels groups as experimental candidates and explains that perimeter overlap is not incident-identity ground truth.

To refresh the curated JSON from a completed run while the local Compose API is running:

```sh
python3 -m scripts.export_static_demo --run-id <completed-job-id>
```

The exporter writes only `web-preview/candidate-run.json`. To deploy the static preview on Vercel, import this GitHub repository, set the project root directory to `web-preview`, and use the static/Other framework preset with no build or install command. Vercel’s [Git deployment guide](https://vercel.com/docs/git) describes repository import and its [build settings guide](https://vercel.com/docs/builds/configure-a-build) describes the project root directory. The repository’s root Compose setup remains the complete local API, worker, and database demo.

#### Saved-run demo

This short preview uses the saved 452-detection run from the audited workspace. It is a static local snapshot; a fresh checkout can create its own saved run by importing the samples and submitting a clustering job as described below.

![WildfireWatch saved candidate run map demo](docs/wildfirewatch-saved-run-demo.gif)

- `GET /health` — database connectivity check.
- `GET /detections?limit=100&offset=0` — list FIRMS detections.
- `GET /perimeters?limit=100&offset=0` — list CAL FIRE perimeter records.
- `POST /clustering/runs` — enqueue a selected method over imported detections. Requires an `Idempotency-Key` header and returns a `job_id`.
- `GET /clustering/runs/{job_id}` — retrieve queued/running/succeeded/failed status; successful jobs also return run metadata and candidate-group summaries.

Both list endpoints accept an optional `bbox=west,south,east,north` in EPSG:4326. `limit` is 1–500; `offset` is zero or greater.

Enqueue a run by selecting `connected_components` or `bounded_diameter`, and supplying distance in meters and time span in seconds. The API canonicalizes the method and numeric parameters as sorted compact JSON, normalizes numeric values to floats, and stores the SHA-256 fingerprint with the idempotency key. Reuse the same key when retrying the same request; the API returns the original job ID. Reusing a key with a different fingerprint returns HTTP 409 without inserting another job. Concurrent submissions are serialized by the unique key in Postgres.

```sh
curl -X POST http://localhost:8000/clustering/runs \
  -H 'Idempotency-Key: wildfirewatch-demo-001' \
  -H 'content-type: application/json' \
  -d '{"method":"bounded_diameter","max_distance_m":1000,"max_time_delta_seconds":21600}'
curl http://localhost:8000/clustering/runs/<job_id>
```

The Compose `worker` service starts with `docker compose up --build -d` and polls Postgres for jobs. Follow its local output with `docker compose logs -f worker`; to run a separate one-shot worker, use `docker compose run --rm worker python -m scripts.worker --once`.

Jobs move through `queued`, `running`, `succeeded`, or `failed`. Claims use PostgreSQL row locks with `SKIP LOCKED`, so workers do not claim the same queued job. A 120-second lease lets another worker recover work after a worker stops; expired jobs are retried up to three attempts and then marked failed. The job retains method, parameters, algorithm version, creation/start/finish times, attempt count, and a sanitized failure reason. Successful jobs create the existing run metadata and candidate-group records. Group summaries include detection count, first/last acquisition time, and WGS84 min/max longitude/latitude bounds. Bounded grouping uses acquired-time/hash ordering and a deterministic greedy assignment; its partition can depend on ordering. Groups remain unvalidated **candidate groups**, not validated incidents. The worker creates the schema on startup, and the importer also creates it for local setup.

## Matching sample and candidate grouping

The historical comparison sample uses the CAL FIRE HUGHES perimeter (2025, 10,396.8 acres; alarm Jan 22 and containment Jan 28). NASA’s `VIIRS_NOAA20_SP` availability covered these dates. A five-day FIRMS sample for Jan 22–26 was fetched over a 10 km buffered perimeter extent and is stored unchanged with a key-free manifest under `data/raw/firms/`. See [DATA_SOURCES.md](DATA_SOURCES.md) for the audit.

Run the reproducible threshold comparison directly against the raw matched samples from the API container:

```sh
docker compose exec api python -m scripts.evaluate_clustering
```

The prototype compares two configurable methods on the same threshold grid (250 m, 1,000 m, and 5,000 m; time windows of 1, 6, and 24 hours):

- `connected_components` is the single-link baseline. Nearby pair links are transitive, so a group can exceed the configured diameter or time span.
- `bounded_diameter` processes detections in acquired-time/hash order and adds a detection to the first group where it is within the configured distance of every member and the group's full time span remains within the configured window. This prevents single-link chaining, but the deterministic greedy partition can depend on processing order and is not a statistically validated incident model.

Both methods retain singleton **candidate incidents**. The evaluation reports group count, singleton count, largest-group share, maximum group diameter, maximum group time span, and group overlap with the final perimeter. Perimeter overlap is a spatial comparison only; the final mapped perimeter is not incident-identity ground truth for each satellite detection, nor does it validate a cluster's incident identity, timing, or fire cause. Threshold sensitivity is descriptive and does not establish operational performance.

On the 370-detection HUGHES sample, the baseline formed 2–267 groups across the grid, while the bounded method formed 10–267. At 1,000 m / 24 h, for example, the baseline put 99.19% of detections into its largest group (2 groups total; 10,563.8 m maximum diameter and 47.37 h maximum span). The bounded method produced 74 groups, a 3.78% largest-group share, a 998.5 m maximum diameter, and a 23.70 h maximum span. This illustrates the chain-control effect and also how strongly outputs depend on method and thresholds; it is not evidence that either partition identifies real incidents.

The imported-data run validation below compares the API runs against the same evaluator using both raw CSVs:

```sh
docker compose exec -T api python -m scripts.evaluate_clustering \
  --firms data/raw/firms/firms_viirs_noaa20_nrt_2026-11-27_2026-11-29.csv \
          data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv
```

For the 452 imported detections, saved runs matched evaluation counts at the checked 1,000 m settings:

| Method | Time limit | Groups | Singletons | Detection count |
|---|---:|---:|---:|---:|
| `connected_components` | 6 h | 74 | 60 | 452 |
| `connected_components` | 24 h | 55 | 31 | 452 |
| `bounded_diameter` | 6 h | 146 | 73 | 452 |
| `bounded_diameter` | 24 h | 127 | 45 | 452 |

Each retrieved run contained 452 distinct member hashes; every hash existed in `firms_detections`, and each group's stored count equaled its returned member-hash count. The API health check returned `{"status":"ok","database":"ok"}`. These are grouping counts, not performance measurements or validated incident identities. The HUGHES final-perimeter overlap remains a spatial comparison only.

## Tests

Install the test extra and run the focused suite:

```sh
python -m pip install -e '.[test]'
python -m pytest
```

The async workflow was also exercised against the running Compose database: two concurrent submissions with one key produced exactly one row/job ID; a reordered, equivalent replay returned that job; and a changed distance with the same key returned HTTP 409 without adding a row. The stored SHA-256 fingerprint matched the canonical request. The job completed once (452 detections, 146 groups at 1,000 m / 6 h). To simulate a stopped worker, a one-shot process claimed another job with a one-second lease and exited; after expiry, restarting the worker reclaimed it and completed on attempt 2 (452 detections, 76 groups at 1,000 m / 1 h). Retrieved member hashes mapped to imported detections. Three deliberately expired claims reached `failed` at attempt 3, confirming the retry cap. These are functional checks, not performance claims.

## Local clustering job benchmark

`scripts.benchmark_clustering` submits actual API jobs and measures submission latency, queue wait (`started_at - created_at`), processing (`finished_at - started_at`), completion rate, and retries. It benchmarks the imported `firms_detections` table and deterministic generated datasets in a separate `benchmark_detections` table. Synthetic points and timestamps are uniform over the California bounding box and 72-hour interval; they are artificial workload inputs and do not represent real fires. The generator is `uniform-ca-v1`, and the default seed is `20261129`.

Run from the project root with the Compose stack up and the samples imported:

```sh
docker compose exec -T \
  -e 'WILDFIREWATCH_BENCHMARK_HOST=MacBook Air Mac16,13; Apple M4 10-core; 16 GB; macOS 26.7.4' \
  -e WILDFIREWATCH_DOCKER_ARCHITECTURE=aarch64 \
  -e WILDFIREWATCH_API_IMAGE_ARCHITECTURE=linux/arm64 \
  -e WILDFIREWATCH_POSTGIS_IMAGE_ARCHITECTURE=linux/amd64 \
  api python -m scripts.benchmark_clustering \
  --synthetic-sizes 1000,2500,5000 \
  --methods connected_components,bounded_diameter \
  --seed 20261129 --repetitions 1 --distance-m 1000 \
  --time-window-seconds 21600 --timeout-seconds 1800 --poll-seconds 0.25 \
  > outputs/clustering-benchmark-2026-11-29.json
```

In this workspace the command was prefixed with `DOCKER_CONFIG=/private/tmp/wildfirewatch-docker-config DOCKER_HOST=unix:///Users/vinaykrishna/.docker/run/docker.sock /Applications/Docker.app/Contents/Resources/bin/docker` because the bundled Docker Desktop CLI was not on `PATH`.

The captured report is [clustering-benchmark-2026-11-29.json](outputs/clustering-benchmark-2026-11-29.json), benchmark ID `467b7cd2-9a22-4429-9ee6-f6db109160c6`. This run used Docker client/server 29.9.3. The host and API image were arm64, but `postgis/postgis:16-3.4` resolved to `linux/amd64` on the arm64 Docker daemon, so PostGIS ran under architecture emulation. Each configuration was measured once; queue wait is also affected by the worker’s two-second polling interval. Treat these as noisy, machine-specific observations only, not general performance claims.

| Dataset | Method | API submit (s) | Queue wait (s) | Processing (s) | Completion | Retries |
|---|---|---:|---:|---:|---:|---:|
| Imported, 452 | Connected components | 0.121 | 0.722 | 0.200 | 100% | 0 |
| Imported, 452 | Bounded diameter | 0.070 | 1.987 | 0.245 | 100% | 0 |
| Synthetic, 1,000 | Connected components | 0.087 | 1.992 | 0.341 | 100% | 0 |
| Synthetic, 1,000 | Bounded diameter | 0.086 | 1.764 | 0.860 | 100% | 0 |
| Synthetic, 2,500 | Connected components | 0.087 | 2.060 | 0.895 | 100% | 0 |
| Synthetic, 2,500 | Bounded diameter | 0.366 | 1.813 | 4.536 | 100% | 0 |
| Synthetic, 5,000 | Connected components | 0.087 | 1.862 | 2.465 | 100% | 0 |
| Synthetic, 5,000 | Bounded diameter | 0.092 | 1.797 | 16.518 | 100% | 0 |

All runs used 1,000 m / 6 h. Each synthetic dataset used seed `20261129` and uniform California-bounds coordinates with timestamps from 2025-01-01 through 2025-01-04 UTC. The generated report records the full run metadata, dataset IDs, parameters, machine/container architectures, individual measurements, and summary. Source CSVs were not changed; benchmark rows are separate and clearly labeled.

Tests cover unpadded UTC timestamp parsing, normalized FIRMS hashes, malformed input, ArcGIS geometry conversion/validation, importer reruns, clustering determinism, idempotent queue submissions, and completed-job retrieval using small database doubles. The async submission, restart/recovery, and retrieved results were separately verified against the real Compose Postgres database. Run the import command above to exercise the source-data constraints and upserts.

## Stop local services

```sh
docker compose down
```

Remove the local database volume as well:

```sh
docker compose down -v
```

## Source audit

See [DATA_SOURCES.md](DATA_SOURCES.md) for source fields, update behavior, terms to verify, the sample selection, and unresolved assumptions. Raw source files and generated outputs stay under ignored local directories.

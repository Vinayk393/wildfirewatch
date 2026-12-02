# Portfolio workspace review

Production publication was authorized after local review. Review locally at http://localhost:8766 after `python3 -m http.server 8766 --directory web-preview`.

## Automated checks

32 pytest checks passed, including four real PostGIS integration tests using a separate disposable database. Coverage includes duplicate detection and perimeter imports, 3857 MultiPolygon geometry, concurrent matching request keys, changed parameters returning 409, SKIP LOCKED claims, abandoned-worker recovery through completion, retry-cap failure, and exact membership consistency. Export integrity checks verify checksums, counts, valid geometries, small positive acreage, and bounded-method limits. One dependency deprecation warning remains: installed Starlette warns about its httpx TestClient integration. GitHub Actions is configured; hosted CI results are verified separately after publication.

## Interface checks

Inspected 390px, 768px and 1440px layouts. No page-level horizontal overflow at any width. Native keyboard controls select groups; details and fit controls update. Changing methods/datasets resets selection. Dataset counts and summaries match the exported artifacts. Missing catalog produces an explicit retry message with disabled selectors; restoration and reload recover. Purple dashed perimeters remain distinct from muted teal points. Text colors #0F172A / #475569 and accent #0F766E are used on white and #F8FAFC; selected buttons use white on #0F766E. Focus outlines are visible. These checks are manual browser checks, not a full assistive-technology audit.

## Evidence

80 measured benchmark jobs (10 repetitions × 8 configurations), plus 8 excluded warm-ups, completed with no retries. Separate submission, queue and processing medians/ranges and every measured observation are in docs/benchmarks. amd64 PostGIS emulation remains active on arm64; measurements are local and noisy. No tail percentile or general performance claim is made.

## Remaining limitations

The preview is a static export, not live monitoring. Candidate identities remain unvalidated; perimeter overlap cannot rank method accuracy. The greedy bounded method is order-dependent. The updated GIF shows the HUGHES map, both clustering methods and selected-group details. Local API map shares palette and typography but keeps its API-backed saved-run form. The browser map uses a simple WGS84 display projection and simplified context geometry, not a survey basemap. Production uses only the static web-preview directory; the backend remains local.

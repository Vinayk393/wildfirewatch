# Data sources and audit notes

This audit uses official documentation, an expanded eight-feature CAL FIRE sample, and both near-real-time and historically matched FIRMS samples. The first local schema, deduplication keys, and provisional candidate-grouping rule are implemented from these observations. Broader ingestion and incident validation still need more representative samples and revision checks.

## NASA FIRMS active-fire detections

**Official entry points**

- [FIRMS active-fire data](https://firms.modaps.eosdis.nasa.gov/active_fire/)
- [FIRMS API documentation](https://firms.modaps.eosdis.nasa.gov/api/)
- [FIRMS API usage tutorial](https://firms.modaps.eosdis.nasa.gov/content/academy/data_api/firms_api_use.html)
- [VIIRS 375 m hotspot field definitions](https://firms.modaps.eosdis.nasa.gov/content/descriptions/FIRMS_VIIRS_Firehotspots.html)
- [MODIS hotspot field definitions](https://firms.modaps.eosdis.nasa.gov/descriptions/FIRMS_MODIS_Firehotspots.html)

For an initial prototype, VIIRS 375 m is a reasonable candidate because FIRMS provides NOAA-20, NOAA-21, and Suomi-NPP variants. This is a source-selection assumption only; the sensor/product and NRT versus standard-processing choice must be confirmed after sample inspection.

### Observed documented fields (VIIRS CSV/API family)

| Field | Documented meaning | Timestamp/interpretation notes |
|---|---|---|
| `latitude`, `longitude` | Center of the nominal 375 m fire pixel | Point location in geographic coordinates; confirm actual file CRS and coordinate precision. A detection is not a fire perimeter. |
| `bright_ti4` | I-4 brightness temperature | Kelvin. |
| `scan`, `track` | Along-scan and along-track pixel size | Actual pixel dimensions vary; nominal 375 m applies at nadir. |
| `acq_date` | Date of VIIRS acquisition | Date component of satellite observation time. |
| `acq_time` | Time of acquisition/overpass | UTC, commonly represented as HHMM integer/string in CSV. The fetched sample includes values like `938` (09:38) without zero-padding; normalize carefully before parsing. |
| `satellite` | Sensor platform identifier | Documented codes include `N` (Suomi-NPP), `N20` (NOAA-20), and `N21` (NOAA-21). |
| `instrument` | Instrument | VIIRS for these products. |
| `confidence` | Algorithm-derived quality indication | VIIRS uses categorical `l`, `n`, `h`; not a probability. Do not treat it as calibrated likelihood. |
| `version` | Collection and processing source/version | May distinguish collection and NRT/RT/URT processing. Preserve source value. |
| `bright_ti5` | I-5 brightness temperature | Kelvin. |
| `frp` | Fire radiative power | Megawatts; pixel-integrated estimate. |
| `daynight` | Day/night observation indicator | Common values `D`/`N`; verify exact source variant. |

MODIS uses a different field profile (including `brightness`, `bright_t31`, and numeric confidence conventions); do not force MODIS and VIIRS into identical source-field assumptions without inspecting both product files.

### Timing, availability, and limits

- `acq_date` + `acq_time` describe the satellite acquisition/overpass, not when a user received the record, when a wildfire began, or when containment occurred. Keep acquisition time distinct from any future retrieval/ingest timestamp.
- FIRMS describes NRT availability and may include RT/URT observations in relevant services. NASA defines RT as available within 60 minutes of overpass; URT may be available sooner. RT/URT observations are removed when corresponding NRT data is processed or after six hours, so records can change during processing.
- FIRMS active-fire downloads/API availability varies by product and recency. The official API supports checking each product's available date range. Do not assume a fixed universal retention window or polling schedule; confirm the selected product's current availability and update behavior.
- The API requires a free FIRMS `MAP_KEY`; usage is rate-limited (documented as 5,000 transactions per 10-minute interval, with larger requests potentially counting as multiple transactions). An API key is not a paid service, but it is a secret and must remain in `.env`.
- These satellite detections are observations, not a complete inventory of fires. Overpasses, cloud/smoke, pixel size, algorithm thresholds, and processing delay affect what appears.

### Fetched sample audit (2026-11-29)

The ignored raw sample `data/raw/firms/firms_viirs_noaa20_nrt_2026-11-27_2026-11-29.csv` was fetched at `2026-11-29T07:53:10Z` for the inclusive requested dates 2026-11-27 through 2026-11-29. It contains 82 rows and the 14 documented VIIRS fields listed above. The observed `acq_date` values are 2026-11-27 and 2026-11-28; there were no rows dated 2026-11-29 in this bounding box at fetch time.

The sample has no missing values in any field. Observed coordinate bounds are latitude 32.158 to 41.2014 and longitude -123.62128 to -114.25692. Acquisition time is split into `acq_date` and `acq_time`; values such as `938` indicate HHMM without a leading zero, and acquisition time is UTC per FIRMS documentation. There were 0 exact duplicate rows and 0 repeated candidate observation keys using latitude, longitude, acquisition date/time, satellite, and instrument. This is a small sample-level check, not a stable source identity guarantee.

The adjacent manifest records the precise UTC fetch time, complete three-date request, row count, and SHA-256 checksum. The CSV is kept byte-for-byte as received; the manifest contains no API key or request URL.

### Historical FIRMS sample matched to CAL FIRE HUGHES

CAL FIRE's sampled HUGHES perimeter is dated 2025, with alarm date `2025-01-22`, containment date `2025-01-28`, and reported area 10,396.8 acres. FIRMS product availability for `VIIRS_NOAA20_SP` at fetch time covered `2018-04-01` through `2026-08-31`, so the HUGHES dates were available. A five-day onset-period sample (`2025-01-22` through `2025-01-26`) was fetched for that perimeter's EPSG:3857 extent buffered by 10 km, then expressed as an EPSG:4326 bounding box.

The untouched response is [`data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv`](data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.csv); its key-free provenance is [`data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.manifest.json`](data/raw/firms/firms_viirs_noaa20_sp_hughes_2025-01-22_2025-01-26.manifest.json). It was fetched at `2026-11-29T08:58:43Z` from NASA FIRMS `VIIRS_NOAA20_SP`, with 370 rows and SHA-256 `a1ecea9806f4d1fbea5d5cf4c0624368930645ed1e67a12a0f33b7c67299ea18`. The manifest records the HUGHES perimeter GlobalID, product, bbox, all requested dates, availability range, row count, and checksum; it contains neither the API key nor a full request URL. Both files are under the existing `data/raw/**` ignore rule.

The 15 CSV columns are `latitude`, `longitude`, `bright_ti4`, `scan`, `track`, `acq_date`, `acq_time`, `satellite`, `instrument`, `confidence`, `version`, `bright_ti5`, `frp`, `daynight`, and `type`. No values were missing. The sample's coordinate bounds were latitude 34.42936–34.58132 and longitude -118.65178 to -118.54286. It contained 361 detections dated Jan 22, 7 dated Jan 23, 1 dated Jan 24, 1 dated Jan 25, and none dated Jan 26. There were no exact duplicates or repeated observation candidates under latitude/longitude + acquisition date/time + satellite + instrument. This window overlaps the perimeter's active dates but does not cover its full containment period.

### License and use terms to verify

NASA FIRMS data is publicly accessible; before redistributing source extracts or derived products, verify the current FIRMS/Earthdata data-use, attribution, and product-specific notices. Cite NASA FIRMS as source, preserve product/version and acquisition metadata, and recheck MAP_KEY/API terms and rate limits when implementation begins. Do not treat public access as blanket permission to imply NASA endorsement.

## CAL FIRE FRAP historical fire perimeters

**Official entry points**

- [CAL FIRE Historical Fire Perimeters](https://www.fire.ca.gov/what-we-do/fire-resource-assessment-program/fire-perimeters)
- [CAL FIRE GIS and data downloads](https://www.fire.ca.gov/what-we-do/fire-resource-assessment-program/gis-mapping-and-data-analytics)
- [Historical Fire Perimeter Data Dictionary (April 2025)](https://34c031f8-c9fd-4018-8c5a-4159cdff6b0d-cdn-endpoint.azureedge.net/-/media/calfire-website/what-we-do/fire-resource-assessment-program---frap/data-dictionary-updated-april-2025.pdf?hash=371C2A47D6A96261C91E0008A1BABC20&rev=99e4dccd9d654a6f9ed9556c0b7e3445)

The perimeter dataset contains separate historical fire (`firep`) and prescribed-burn (`rxburn`) layers. Select and inspect the wildfire layer explicitly; do not assume every polygon is an unplanned wildfire.

### Documented historical fire attributes

The April 2025 dictionary lists these fire-perimeter fields:

| Field | Documented meaning / notes |
|---|---|
| `STATE` | State where fire started. |
| `YEAR_` | Year fire started. |
| `AGENCY` | Direct protection agency responsible. |
| `UNIT_ID` | ICS code for responsible unit. |
| `FIRE_NAME` | Uppercase fire name without “fire” or “incident”. |
| `INC_NUM` | Responsible agency emergency command center incident number. |
| `ALARM_DATE` | Date of discovery. |
| `CONT_DATE` | Containment date; not necessarily the date burning ended. |
| `CAUSE` | Coded ignition cause; values are domain-coded and can be unknown. |
| `C_METHOD` | Coded method used to collect perimeter data. |
| `OBJECTIVE` | Coded response tactic (e.g., suppression or resource benefit). |
| `GIS_ACRES` | GIS-calculated area in acres. |
| `COMMENTS` | Miscellaneous comments. |
| `COMPLEX_NAME`, `COMPLEX_INCNUM` | Complex association where available; lineage notes that fields/identifiers have changed across releases, including `COMPLEX_ID`. |
| `IRWINID` | Incident identifier; older records may lack it. |
| `FIRE_NUM` | Former numbering system preceding incident numbers. |
| geometry | Fire perimeter polygon geometry; inspect actual format, geometry validity, multipart representation, and CRS from the chosen release. |

### Expanded CAL FIRE sample inspected

Fetched at `2026-11-29T08:05:45Z` from the official [CAL FIRE ArcGIS FeatureServer, layer 0](https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/California_Historic_Fire_Perimeters/FeatureServer/0), source title **California Fire Perimeters (all)**. The expanded sample response is saved unchanged as [`data/raw/calfire/calfire_fire_perimeters_varied_sample_2026-11-29.json`](data/raw/calfire/calfire_fire_perimeters_varied_sample_2026-11-29.json), SHA-256 `3b07036e2472c345e00a5cd5b247d5de3daa00b3224334f5814899ddbd753dae`. The path is covered by `data/raw/**` in `.gitignore`.

**Selection method:** retained the original three lowest positive-area records, then added five records from different year and acreage bands, including both null and non-null `IRWINID` cases. The eight records span years 1980, 2005, 2011, 2016, 2017, 2024, and 2025 and `GIS_ACRES` from about 0.0009 to 10,396.8. The five added records cover roughly 10, 100, 1,000, and 10,000-acre scales; `IRWINID` is present for the 2016 and 2025 additions and absent for the 1980, 2005, and 2011 additions. The very small retained records are unusual and this purposive sample is not representative of the full dataset.

The response contains 8 polygon features (`esriGeometryPolygon`) and reports spatial reference `wkid: 102100`, `latestWkid: 3857` (Web Mercator Auxiliary Sphere / EPSG:3857). It contains 22 fields: `OBJECTID`, `YEAR_`, `STATE`, `AGENCY`, `UNIT_ID`, `FIRE_NAME`, `INC_NUM`, `IRWINID`, `ALARM_DATE`, `CONT_DATE`, `CAUSE`, `C_METHOD`, `OBJECTIVE`, `GIS_ACRES`, `COMMENTS`, `COMPLEX_NAME`, `COMPLEX_ID`, `FIRE_NUM`, `GlobalID`, `DECADES`, `Shape__Area`, and `Shape__Length`.

Null counts in the 8-feature sample: `FIRE_NAME` 2, `IRWINID` 4, `OBJECTIVE` 1, `COMMENTS` 6, `COMPLEX_NAME` 8, `COMPLEX_ID` 8, and `FIRE_NUM` 6. All other listed fields were populated. Geometry check: all 13 rings were closed, and all 8 reconstructed polygon/multipolygon geometries passed Shapely 2.2.0 validity checks; no invalid rings or unassigned holes were found.

`GlobalID` was non-null for all 8 records and unique within this expanded sample (8 distinct values). The service metadata declares it the Global ID field, non-nullable, and non-editable; CAL FIRE release notes say Global ID was added to track records, including those predating IRWIN IDs, so it remains the strongest stable-identifier candidate to validate across versions. `OBJECTID` was also unique here but is a service row ID, not a cross-release identity. The sample's 4 populated `IRWINID` values and 4 nulls show why that field cannot be assumed present for historical records. These sample checks do not establish dataset-wide uniqueness or stability across annual releases.

The official dictionary describes `ALARM_DATE` as discovery date and `CONT_DATE` as containment date. Both are dates, not precise event timestamps. The source's documented date representation and historic null/partial-date behavior must be checked against the selected release. An earlier release had dates that could be null when only a year was known; use `YEAR_` where appropriate rather than fabricating a day.

### Update cadence, completeness, and stability

- CAL FIRE FRAP states the statewide fire-history geospatial dataset is updated annually in spring, combining standardized digitized perimeters from CAL FIRE and cooperating agencies. New versions may also correct or remove past records.
- The page reports release `Firep25_1` in April 2026. Pin the downloaded version/date and URL for reproducibility; later annual releases may change records and geometry.
- Mapping thresholds and inclusion criteria vary by agency and historical period. The database is incomplete; missing fires, duplicates, generalized boundaries, incomplete attributes, and later corrections are documented by CAL FIRE. The perimeter represents the mapped extent, not necessarily the burned area within that outline.
- Fields and identifiers have evolved over time. Treat the dictionary as a guide to a release, not a guarantee of uniform populated values or stable keys across all historical records.

### License and use terms

CAL FIRE's download page says users agree to its terms: the State makes no accuracy/warranty representation; users must cite CAL FIRE as original source and clearly identify modifications; distribution is not restricted, and users are encouraged to direct others to CAL FIRE for updated data. Recheck the current page terms before redistribution or publication and include source/version attribution in derived outputs.

## Remaining assumptions before broader ingestion or clustering

1. The first importer uses `VIIRS_NOAA20_NRT`; confirm whether additional FIRMS sensor families or standard-processing products are in scope before broadening it.
2. `acq_date` plus unpadded `acq_time` is parsed as UTC acquisition time, separate from retrieval time. NRT revisions and cross-fetch identity behavior still need observation over multiple fetches.
3. Preserve source/version/platform fields and untouched raw files so revised detections can be compared. No stable FIRMS source identifier is assumed; the current unique key is a canonical hash of the complete normalized observation.
4. The audited CAL FIRE response reports ArcGIS `102100` / latest `3857`, and sampled geometries passed validity checks. Verify CRS and field/null behavior against a pinned bulk release as well as this changing live service.
5. Do not assume a point detection belongs to a historical perimeter, an active named incident, or a single cluster. Any spatial/temporal association or clustering rule needs a separate documented decision and validation set.
6. Audit official source terms and attribution text at the point of data redistribution.


## Portfolio display exports

The HUGHES-only display selects imported rows whose recorded `source_file` contains `hughes`; the mixed display uses all 452 imported rows. These fixed audited sample counts are asserted by `scripts.export_portfolio` to prevent accidentally labeling a different dataset. Both methods are saved separately using identical 1,000 m / 21,600 s limits. `web-preview/catalog.json` records actual saved-run UUIDs, full-precision summary metrics and file checksums. Point coordinates are rounded to four decimal degrees; acquisition ranges and bounds are group summaries. Perimeters use Shapely topology-preserving simplification at 0.0005 degrees and preserve original positive acreage. Source downloads remain untouched and ignored.

The bundled California context boundary comes from U.S. Census TIGERweb `State_County/MapServer/0`, filtered to STATE=06 and returned in EPSG:4326. It is simplified at 0.01 degrees for display. `web-preview/assets/PROVENANCE.json` records the exact public source query, retrieval time, original-response and derived-file SHA-256 checksums, and Census usage page. Census government geographic data is public domain; no accuracy warranty is implied. The boundary is display context, not a legal boundary determination.

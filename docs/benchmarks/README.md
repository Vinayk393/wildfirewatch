# Local clustering job measurements

[Historical single-repetition report](historical-2026-11-29.json) · [Repeated report with all 80 measured observations](repeated-2026-12-01.json)

Historical measurements remain single observations and must not be treated as a performance baseline with statistical precision.

## Repeated run protocol

Apple M4 MacBook Air, 10 cores, 16 GB. Docker daemon aarch64; API linux/arm64; PostGIS linux/amd64 under emulation. API container Python and OS details are in the report. No cloud services. One warm-up job per dataset/method is excluded, followed by 10 measured repetitions per configuration. Jobs are submitted sequentially (concurrency 1). Both methods use 1,000 m / 6 h. Client completion polling: 0.25 s; worker idle polling: 2 s, unchanged. Queue wait is measured separately from processing using database timestamps. API submission uses a client monotonic clock. Imported workload: 452 detections. Artificial workloads: 1,000, 2,500 and 5,000 uniform California coordinates over 72 hours, seed 20261129; not modeled fires.

```sh
docker compose exec -T \
  -e 'WILDFIREWATCH_BENCHMARK_HOST=Apple M4 MacBook Air; 10 core; 16 GB' \
  -e WILDFIREWATCH_DOCKER_ARCHITECTURE=aarch64 \
  -e WILDFIREWATCH_API_IMAGE_ARCHITECTURE=linux/arm64 \
  -e WILDFIREWATCH_POSTGIS_IMAGE_ARCHITECTURE=linux/amd64 \
  api python -m scripts.benchmark_clustering \
  --repetitions 10 --warmup 1 --synthetic-sizes 1000,2500,5000 --poll-seconds .25 \
  > docs/benchmarks/repeated-2026-12-01.json
```

The captured run executed the same script in the existing local API container after copying the updated benchmark module into it. No application or algorithm changes were made inside that container. The preserved invocation is in the JSON; the command above reproduces it after rebuilding the current checkout.

All times below are seconds, median [minimum–maximum]. Individual observations, status and retries are in the JSON. No tail percentiles are reported: ten observations give very limited tail precision. Polling, other local activity and architecture emulation introduce noise; these are machine-specific observations, not general performance claims.

| Dataset | Method | Submit | Queue wait | Processing | Completion | Retries |
|---|---|---|---|---|---|---|
| imported-452 | connected_components | 0.073 [0.068–0.172] | 1.947 [1.819–2.098] | 0.181 [0.173–0.867] | 100% | 0 |
| imported-452 | bounded_diameter | 0.072 [0.071–0.126] | 1.835 [1.811–1.906] | 0.240 [0.233–0.244] | 100% | 0 |
| synthetic-uniform-ca-1000 | connected_components | 0.089 [0.087–0.097] | 1.911 [1.785–2.214] | 0.316 [0.300–0.378] | 100% | 0 |
| synthetic-uniform-ca-1000 | bounded_diameter | 0.086 [0.085–0.094] | 1.893 [1.820–2.085] | 0.863 [0.846–0.880] | 100% | 0 |
| synthetic-uniform-ca-2500 | connected_components | 0.086 [0.084–0.096] | 1.913 [1.785–2.064] | 0.862 [0.857–0.907] | 100% | 0 |
| synthetic-uniform-ca-2500 | bounded_diameter | 0.087 [0.086–0.097] | 1.878 [1.752–2.039] | 4.320 [4.272–4.370] | 100% | 0 |
| synthetic-uniform-ca-5000 | connected_components | 0.089 [0.085–0.110] | 1.887 [1.729–2.018] | 2.474 [2.428–3.817] | 100% | 0 |
| synthetic-uniform-ca-5000 | bounded_diameter | 0.105 [0.091–0.348] | 1.798 [1.584–1.951] | 18.129 [16.335–21.150] | 100% | 0 |

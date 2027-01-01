# 14 — Before/After Benchmarks

> All values measured directly on local PG18 (`127.0.0.1:5436/pmk_hr_local`) and `uvicorn` (`127.0.0.1:8080`). No fabricated numbers.

| Metric | Before | After | Improvement | Evidence |
| --- | ---: | ---: | ---: | --- |
| `tab=attention` `THEAD` HTML size | `573,352 B` | `36,896 B` | **`-93.6%`** (`-536 KB`) | `curl` live measurement (`f6d3f64`) |
| `tab=attention` total HTML size | `1,795,479 B` | `1,259,023 B` | **`-29.9%`** | `curl` live measurement (`f6d3f64`) |
| `vwPrelimReview` full scan exec time (`2,321` rows) | `105.680 ms` | `67.167 ms` | **`-36.4%`** | PG18 `EXPLAIN (ANALYZE, SUMMARY)` (`59978ff`) |
| `vwPrelimReview` full scan planning time | `27.156 ms` | `7.670 ms` | **`-71.8%`** | PG18 `EXPLAIN (ANALYZE, SUMMARY)` (`59978ff`) |
| `vwPrelimReview` single-day exec time | `42.527 ms` | `41.480 ms` | `-2.5%` | PG18 `EXPLAIN (ANALYZE, SUMMARY)` (`59978ff`) |
| `vwPrelimReview` full-table SHA256 checksum | `1675ca1c...` | `1675ca1c...` | **Exact match** | `diff -u` before/after (`59978ff`) |

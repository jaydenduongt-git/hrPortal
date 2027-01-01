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
| `tab=attention` live wire size (`GZipMiddleware`) | `1,275,818 B` | **`34,982 B`** | **`-97.3%`** (`36.5×`) | `curl --compressed` live (`P2`) |
| `tab=attention` live TTFB / total | `972.8 ms` | **`103.6 ms`** | **`-89.3%`** (`9.4×`) | `curl` live (`P1 + P2`) |
| `tab=attention` warm `TestClient` SQL (`queries`) | `138.5 ms` (`4` q) | **`66.5 ms`** (`3` q) | **`-52.0%`** | SQLAlchemy listener (`P1` `MATERIALIZED` CTE) |
| `/partials/duyet-cong/filter-options` total | `173.0 ms` (`3` evals) | **`79.1 ms`** (`1` eval) | **`-54.3%`** | `curl` / `TestClient` (`P1`) |
| `tab=good` live wire size (`GZipMiddleware`) | `305,535 B` | **`13,108 B`** | **`-95.7%`** (`23.3×`) | `curl --compressed` live (`P2`) |
| `/lich` live wire size (`GZipMiddleware`) | `308,408 B` | **`16,825 B`** | **`-94.5%`** (`18.3×`) | `curl --compressed` live (`08a2c94`) |
| `vwPrelimReview` full scan (PG18, Migration `084`) | `346.9 ms` (`2,026` buf) | **`34.4 ms`** (`54` buf) | **`-90.1%` / `-97.3%` buf** | `EXPLAIN (ANALYZE, BUFFERS)` + exact `2,321`-row parity |
| `vwEmployeeSummary` (PG18, Migration `084`) | `101.2 ms` (`122` buf) | **`35.0 ms`** (`60` buf) | **`-65.4%`** (`2.9×`) | `EXPLAIN (ANALYZE, BUFFERS)` + exact SHA256 match |
| `vwBranchSummary` (PG18, Migration `084`) | `75.1 ms` (`107` buf) | **`35.2 ms`** (`60` buf) | **`-53.1%`** (`2.1×`) | `EXPLAIN (ANALYZE, BUFFERS)` + exact SHA256 match |
| `vwDailyAttendance` (PG18, Migration `084`) | `70.8 ms` (`110` buf) | **`36.1 ms`** (`60` buf) | **`-49.0%`** (`2.0×`) | `EXPLAIN (ANALYZE, BUFFERS)` + exact SHA256 match |

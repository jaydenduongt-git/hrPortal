# 05 — Business Rule Traceability (`hrPortal @ 59978ff`)

| Rule ID | Condition Evaluated | Source File & Line | Test Case | Expected | Actual | Status |
| --- | --- | --- | --- | --- | --- | --- |
| `BR-00.2` | Double-tap gap `<= 900s` deduplicated in `punch_dedup` | `db/views/vwPrelimReview.sql:10-20` | Live PG18 `EXPLAIN` (`Rows Removed by Filter: 138`) | Raw taps kept, dupes dropped | `138` dupes filtered | `PASS` |
| `BR-01.2` | Contiguous 2-shift 2-punch deducts `-60m` (`PMK00157` `2026-12-28`) | `db/views/vwPrelimReview.sql:85,139` | `tests/test_batch_b_regression.py::test_live_pg_auto_10h_and_contiguous_shifts` | Row 1: `602/602/0/1.00`, Row 2: `0/0/0/0.00` | `602/602/0/1.00`, `0/0/0/0.00` | `PASS` |
| `AUTO_10H` | Date-effective override `600/480/0/120/1.00` on `PMK00018`, `PMK00062` | `db/views/vwPrelimReview.sql` + Migration `080` | `tests/test_batch_b_regression.py::test_live_pg_auto_10h_and_contiguous_shifts` | `600/480/0/120/1.00` per day | Exact match | `PASS` |
| `AUTO_10H` (Drift) | Engine hardcoded set vs DB `coreBrdEmployeeOverride` | `payroll/engine.py:176-177` vs `coreBrdEmployeeOverride` | Not yet unified | Single SSOT | Dual source (same values today) | `UNKNOWN` (flag) |
| `SEC-4EYES` | `APPROVER_*` forced to own team on `/duyet-cong/so-bo` & `export.csv` | `app/auth.py:205`, `app/main.py:3755,4203` | `tests/test_batch_c3.py` | `?group=ALL` → `BAN_HANG` | `BAN_HANG` | `PASS` |
| `PAY-LOCK` | `LOCK` checksum covers `dayMin`, `nightMin`, `otMin`, `totalWorkingMin`, `totalManDay` | `db/migrations/081_checksum_components_and_daterange.sql` | `tests/test_batch_c1_security.py` | All 5 fields + sargable range | Verified SQL + applied 2× | `PASS` |
| `BR-00.1` | Flag `> 16h` (`> 960m`) days | `db/views/vwPrelimReview.sql` | Pending fixture test (`2` live days noted in `1fd9421`) | Flagged in attention | Not yet fixture-tested | `UNKNOWN` |

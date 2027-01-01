# 06 — Model 1 Findings (Gemini — Business Logic & Correctness)

- **Model:** Gemini (Antigravity) · **Baseline:** `59978ff` (extends blind audit `1fd9421`)

## Verified & Fixed in This Session
1. **B-LOGIC-01 (P0, Fixed in `3bbec4b`):** `AUTO_10H` split corrected from `600/0` to `480/0/120/1.00` in both `approved_schedule_base` and `unscheduled_punches`, date-effective on `attendanceDate`.
2. **B-LOGIC-02 (P1, Fixed in `3bbec4b`):** `tong_cong.html` now renders truncation warning banner when `matrix.truncated == True`.
3. **B-LOGIC-03 (P0, Fixed in `3bbec4b`):** Removed accidental `ORDER BY` inside `count(*) OVER` on contiguous 2-shift `totalManDay` (caught during pre-commit review).

## Remaining / Open (Pending Cross-Review)
- **OPEN-01 (P2, Probable):** `payroll/engine.py:176-177` still maintains hardcoded `DEFAULT_FIXED_10H_EMPLOYEES` separately from `hr."coreBrdEmployeeOverride"`.
- **OPEN-02 (P2, Unverified):** `2` live `> 16h` days (`BR-00.1`) and `1` multi-shift odd-punch day noted in `1fd9421` still need fixture tests.
- **OPEN-03 (P2, Verified):** `2` pre-existing live-data failures in `tests/test_portal_app.py` (`emp_cnt = 18 < 55` and header assertion).

## Batch B5 Findings (`ingest/` + `hr-attendance/src/`, 19 files; dirty `syncDailyReviewGsheet.py` skipped)
- **B5-LOGIC-01 (P1, Verified):** `ingest/mitaco/syncDaemon.py:448-458` (`_load_locked_attendance_dates`) catches `except Exception: return set()` (fail-open: treats locked days as unlocked if query fails).
- **B5-LOGIC-02 (P3, Verified):** `ingest/mitaco/syncEmployeePayroll.py:495-611` still retains dead legacy `corePayrollFinal` sync code (retired in Migration `072`).
- **B5-SEC-01 (P0, Confirmed w/ M2):** Legacy `hr-attendance/src/*` writers share `MSSQL_DB` via `create_mssql_engine()` without the read-only guard in `ingest/mitaco/reader.py:150`. Needs explicit `DEC-*` to retire or add fail-closed guard.

## Batch B4 Findings (`app/templates/` + `app/static/`, 58 files)
- **B4-SEC-01 (Low, Verified):** `app/static/prelim-bulk.js:686` interpolates raw `String(err)` into `innerHTML` instead of `textContent`.
- **B4-CACHE-01 (Med, Verified):** `app/templates/base.html:12,13,17` load `filters.js`, `nav.js`, and `lich-share.js` without `?v=XX` cache-buster despite `immutable` 1-year `/static/*` caching.
- **B4-BASELINE (PASS):** `0` `|safe`, `0` inline `style=`, `0` `<style>`, `0` `eval()`, `0` unreferenced template files across all 43 templates.

## Batch B6 Findings (`db/migrations/` + `db/`, 84 files + live PG18 catalog)
- **B6-HYGIENE (PASS):** `0` violating `SECURITY DEFINER` functions (`56/56` owned by `hr_adjust_owner`, `0` `PUBLIC EXEC`, pinned `search_path`); `0` timestamp columns violating `...Date` suffix rule.
- **B6-PERF-01 (P1, Live PG18):** `coreEmployeeAlias` has **`9,172,657` seq scans (`1.34B` tuples read)**; `coreShiftAssignmentAudit` accumulated `1,907,815` seq scans (`idx_scan=2` after Migration `077`).
- **B6-TX-01 (P1, Verified):** Migrations `001..058` and `060` lack explicit `BEGIN;`/`COMMIT;`.

## Batch B7 Findings (`tests/` + `hr-attendance/tests/`, 17 files)
- **B7-QA-01 (P2, Verified):** `hr-attendance/tests/test_smoke.py:6` is literally `self.assertTrue(True)` (empty pass).
- **B7-QA-02 (P1, Verified):** `tests/test_pg_integration.py:34-37` and `tests/test_portal_app.py:340` silently `skipTest` when PG18 is unreachable on `127.0.0.1:5436`.

## Batch B8 Findings (`docs/`, `requirements/`, `compose.yaml`, configs, 49 files)
- **B8-SUPPLY-01 (PASS):** `0` unpinned dependencies in `requirements/*.txt`; `0` tracked secrets or `.env` files in `compose.yaml`, `requirements/`, `docs/`, `hr-attendance/docs/`.

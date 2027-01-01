# 07 — Model 2 Findings (Claude Code — Performance & Code Optimization)

- **Model:** Claude Code (`claude -p --permission-mode plan`) · **Login expires:** `2027-01-07..10`
- **Status:** Completed reviews on `1fd9421` and diffs `756d4a1..59978ff`.

## Key Verified Catches (Fixed)
- Caught `get_engine(settings)` signature bug in `app/auth.py` (would cause 503 outage in `iap` mode) — fixed in `69f8458`.
- Caught `IntegrityError` vs `DBAPIError` SQLSTATE (`55000`, `22023`, `P0002`) in `commit_drive_excel_import_atomic` — fixed in `69f8458`.
- Caught `'LOCKED'` exclusion risk in `unscheduled_punches` — reverted in `3bbec4b`.
- Caught `except Exception` swallowing `AssertionError` in `tests/test_batch_b_regression.py` — fixed in `3bbec4b`.

## Open Non-Blocking Nits Recorded for Later Batches
- `app/main.py:3975-3977`: still compares `role_code` directly instead of calling `team_scope_group()`.
- `app/auth.py`: session `isActive` DB lookup runs per request on `pool_size=2, max_overflow=0` — consider 30–60s TTL cache under load.
- `app/main.py` lazy filter partial: still runs counts query and `limit=1` row query on dropdown open; unused `selected` query param.
- `db/views/vwPrelimReview.sql`: `NULL` `effectivePunchDate` edge case in `punch_grouped` (`punchTsArr[n]` vs `max()`).

## Batch B5 Findings (`ingest/` + `hr-attendance/src/`, 19 files; dirty `syncDailyReviewGsheet.py` skipped)
- **[P0 — `MITACOSQL` Write Guard Gap]** `hr-attendance/src/common.py:109-129` (`create_mssql_engine`) shares `MSSQL_DB` with `ingest/mitaco/reader.py:182-188` without the read-only guard. Legacy writers: `ingestReviewedToMssql.py:431,470,480,499,529,556`, `extractScheduleFromPic.py:530-556`, `syncShiftPunchRules.py:243,253`, `extractScheduleFromDriveExcel.py:675 --write-db`. Plus `reader.py:148-179` is app-level regex only (no DB-level read-only login / `ApplicationIntent=ReadOnly`).
- **[P1 — Data Integrity]** `ingestReviewedToMssql.py:529-559` runs 3 separate transactions and runs FINAL payroll refresh even if punch-rule sync fails (`:551-553`).
- **[P1 — Fail-Open Lock Helper]** `ingest/mitaco/syncDaemon.py:447-458` (`_load_locked_attendance_dates`) catches `except Exception: return set()`.
- **[P1 — Possible Heartbeat Drift]** `ingest/mitaco/reader.py:244-245` `rowcount` after `executemany` with `ON CONFLICT DO NOTHING` needs verification.
- **[P2 — Connection Churn & `sys.path` Growth]** `syncDaemon.py:540` creates a new PG engine every cycle without `dispose()`; `reader.py:182-184` (`load_mita_engine`) creates a new MSSQL engine + appends to `sys.path` on every call.
- **[P2 — N+1 Loops]** `syncEmployeePayroll.py:261-339`, `syncShiftTemplates.py:123-300`, `loadWeek53.py:240-262`.
- **[P3 — Dead / Duplicate Code]** `syncEmployeePayroll.py:495-611` (`corePayrollFinal` retired in Migration `072`); `syncDaemon.py:382,447,461` helpers only called in tests; duplicate `corePunch` INSERT at `reader.py:222-234` vs `:284-296`.

## Batch B4 Findings (`app/templates/` + `app/static/`, 58 files)
- **[Med — Security/Phishing]** `app/templates/base.html:157-159`: `sync_msg` reflects arbitrary query string text inside trusted banner (`✓ {text}`).
- **[Med — Correctness/Perf]** `app/static/lich-week-card.js:293-297`: failed/non-OK fetch cached as `""` permanently; never invalidated after DnD edits.
- **[Med — Correctness]** `app/static/prelim-bulk.js:722`: modal refetch skips `r.ok` check (403/500 page rendered into modal host).
- **[Med — Dead Code]** `partials/sync_badge.html` + `/partials/sync-badge` (`app/main.py:1970`) never loaded anywhere.
- **[Med — Perf]** `portal.css` (163 KB, 8,252 lines, 84 dup selector headers) & `lich-dnd.js`/`hr-grid.js`/`prelim-bulk.js` loaded unminified everywhere.
- **[Low — Polling/Cache/A11y]** `sync_panel.html:8` polls hidden tabs; `base.html:11-13,17` missing `?v=`; missing `aria-label` on `✕` buttons (`schedule.html:79`, `aliases.html:18`, `employee_week_card.html:13`) & placeholder-only inputs (`adjustments.html:25,98`, `punch_detail.html:160`, `chot_cong.html:71`).

## Batch B6 Findings (`db/migrations/` + `db/`, 84 files)
- **[P1 — Half-Apply Risk]** `001..058` and `060` lack `BEGIN;`/`COMMIT;`; `.github/workflows/ci.yml:95` and `README.md:24` invoke `psql -v ON_ERROR_STOP=1 -f` without `--single-transaction`.
- **[P1 — Dead Parity View]** `vwPayrollCurrent` (`009:11-12`) still reads retired empty `corePayrollFinal`; `payroll/recomputeAndVerify.py:82` still compares against it.
- **[P2 — Duplicate Index]** `idxCoreAttendanceReviewActive` (`032:31`) duplicates unique `uxAttendanceReviewDecisionActive` (`026:38`).
- **[P2 — Unindexed FKs]** `coreSchedApprovalAudit.versionId` (`025:70`), `coreSchedUnresolvedEmployee.(batchId, versionId)` (`049:30-31`), `coreShiftAssignment.workBranchId` (`015:15`), `corePunchAdjustment.periodMonth` (`004:173`), `coreEmployee.branchId` (`001:63`), `coreRotationPattern.(templateId, coverBranchId)` (`015:103-104`).
- **[P2 — Constraint / Lock Timeout]** Auto-named `"corePunchAdjustment_check1"` (`004:195`, rebuilt in `064/065/069`); only `047` sets `lock_timeout`.
- **[P2 — CI Idempotency Gap]** `ci.yml:97` skips `001..006` and `040..073`.
- **[P3 — Broad Grant]** `070:13` grants `hr_adjust_owner` DML on all `hr` tables (including `pii*`/audit tables).

## Batch B7 Findings (`tests/` + `hr-attendance/tests/`, 17 files; 93 root ran: 2 FAIL, 20 SKIP; 34 hr-attendance OK)
- **[P0 — Red Suite on `main`]** `tests/test_portal_app.py:280` expects `"No Punch (33)"` on retired `/risk`; `:370` requires `>= 55` employees (local DB has `18`) and hardcodes host/port ignoring `TEST_PG_URL`.
- **[P0 — Empty/Static Parity]** `tests/test_portal_app.py:369-372` wraps checks in `if emp_cnt > 0:` using `float()`; `test_payroll_parity.py` uses fixed golden numbers (never queries live view/MSSQL).
- **[P1 — Silent Skips in CI]** `root-tests` (`ci.yml:37`) lacks PG service → `20` skipped green on PRs (`19` in `test_pg_integration.py` + `test_batch_b_regression.py:166` + `test_portal_app.py:339`).
- **[P1 — Masked Maker-Checker]** `tests/test_portal_app.py:74-107` checks bare `403` without sending a CSRF token (`verify_csrf` would return `403` even if `require_permission` were removed).
- **[P1 — Mock-Only Savepoint & Hardcoded Dates]** `tests/test_batch_c2.py:26-35` `_FakeNested` never rolls back; `test_batch_b_regression.py:169-213` and `test_pg_integration.py` rely on fixed 2026-12 dates/PMK codes.
- **[P2 — Gaps / Dead / Dups]** Zero concurrency tests; `hr-attendance/tests/test_smoke.py:6` is `assertTrue(True)`; `test_sync_daemon.py:60-74` overlaps `test_sync_daemon_window.py:12-28`; several tests grep text instead of asserting behavior (`test_hr_schema.py:11`, `test_batch_c1_security.py:39`, `test_batch_c3.py:34`).

## Batch B8 Findings (`docs/`, `hr-attendance/docs/`, `requirements/`, `compose.yaml`, configs, 49 files)
- **[HIGH — Supply Chain]** `.github/workflows/ci.yml:51-53`: `pip-audit` only scans `hr-attendance/requirements.txt`, NOT `requirements/portal.txt` (Cloud Run); Pillow waiver comment inaccurate (`app/schedule_png.py:10` uses it at runtime).
- **[HIGH — Unpinned Deps]** `hr-attendance/requirements.txt:1-11`: all 11 deps use `>=`; `google-auth` imported directly without being listed.
- **[HIGH — Env Docs]** `.env.example:1-22`: missing `SESSION_SECRET`, `CSRF_SECRET`, `WRITE_DATABASE_URL`, `PG_ADMIN_URL`, `SYNC_PG_URL`, `PG_URL`, `LICH_PNG_*_FONT_PATH`.
- **[HIGH — Doc Drift]** `AGENTS.md:26`, `PLAYBOOK_AND_SOP.md:111`, `BRD_VA_HUONG_DAN_REVIEW_HR.md:43-44,75` still hardcode `PMK00018`/`PMK00062` instead of `hr."coreBrdEmployeeOverride"` SSOT.
- **[MED — Migration / CI / Makefile]** `README.md:24` & `QUY_TRINH_...md:132-134` omit `--single-transaction`; duplicate `047_*` migration prefix; Actions pinned by mutable tags `@v4/@v5`; `hr-attendance/Makefile:1` falls back to system `python3`.

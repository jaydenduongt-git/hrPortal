# 16 — Change Log

| Commit | Batch | Summary |
| --- | --- | --- |
| `756d4a1` | Gate | Mandatory 3-model pre-commit review receipts & hooks (`pre-commit`, `pre-merge-commit`, `commit-msg`, `pre-push`, `18/18` tests) |
| `3bbec4b` | B redo | Migration `080`: `AUTO_10H` `600/480/0/120/1.00`, date-effective join, `LOCKED` period guard, `truncated` banner, Drive download isolation |
| `4b63aa3` | C1 | Migration `081`: decouple `SESSION_SECRET` from `CSRF_SECRET`, add `dayMin`/`nightMin`/`otMin` + sargable range to `LOCK` checksum |
| `69f8458` | C2 | Atomic `REPLACE_SCRATCH` / `REPLACE_DRAFT` import with savepoints + real-time session `isActive`/`roleCode` re-check |
| `5d5fbc3` | C3 | `team_scope_group` SSOT, scope `export.csv`, remove 8 unused imports |
| `f6d3f64` | C4 | Lazy-load header filter dropdowns (`-536 KB` / `-93.6% THEAD`) |
| `59978ff` | C5 | Migration `082`: single-pass `punch_grouped` CTE (`-36.4%` exec, exact checksum match) |
| `7f2bb4c` | Audit | Scaffolded `docs/code-audit/01..18-*.md` + `PROGRESS.md` baseline at `59978ff` |
| `46b1310` | Audit | Recorded Batches B4–B8 substantive findings by Model 1 + Model 2 (`246/246` in-scope; Codex pending `13:09`) |
| `04d4fec` | D1 | Fail-closed lock helper, safe modal error DOM (`textContent`), `!r.ok` checks, non-empty cache, asset `?v=` bumps, `.env.example` secrets |
| `5a2b81e` | D2 | CI conditional `--single-transaction`, `pip-audit requirements/portal.txt` (review `2027-02-01`), exact cross-view parity test, `/risk` `302` test, removed empty `test_smoke.py` |
| `84b26cc` | D3 | `pg_eng.dispose()` per `syncDaemon` cycle, `_MITA_ENGINE` singleton + `sys.path` dedup, dropped dead lock helper, declared `google-auth>=2.30.0`, added `test_audit_d3_lifecycle.py` |
| `b398adb` | B6 (`083`) | Migration `083`: dropped duplicate `idxCoreAttendanceReviewActive`, indexed FK `coreShiftAssignment.workBranchId`, added `test_migration_083.py` *(zero Google Sheets edits)* |
| `f9ae355` | Cleanup | Removed 325 lines of retired `corePayrollFinal` sync code in `syncEmployeePayroll.py`; fail-closed `ValueError` on `sync_payroll=True` |
| `a418416` | Docs | Synced `PROGRESS.md`, `15-regression-test-results.md`, `16-change-log.md`, and SOP retired payroll wording to `f9ae355` |
| `08a2c94` | Perf P1+P2 | Single-pass `MATERIALIZED` CTE in `fetch_prelim_review`, `GZipMiddleware(minimum_size=1024)`, BREACH-safe masked CSRF tokens (`-97.3%` wire, `-89.3%` TTFB) |

# 08 — Model 3 Findings (Codex — Architecture & Quality Assurance)

- **Model:** ChatGPT / Codex (`codex exec -s read-only`, default `high` / docs-only `medium` / explicit `xhigh` override)
- **Latest Backfill Audited:** `fc5e350` (covering `756d4a1..fc5e350`, 16 commits; `209,946` tokens, `2027-01-01 15:37 +07:00`)
- **Subsequent Commits Landed:** `136e1f9` (Batch E1, `DEC-AUDIT-E1-001`), `ab61d22` (Batch E1b / migration `087`, `DEC-AUDIT-E1B-001`), `0cf5de5` (gate `high`/`xhigh`), `d352605` (audit docs), `a6ba13f` (Batch E2 / migration `088`, `DEC-AUDIT-E2-001`), `3b0d839` (Batch E3), `6092eba` (gate `medium`/`high`)
- **Overall Backfill Verdict @ `fc5e350`:** **`VERDICT: FAIL`** (real, independent; zero fake consensus)

## Completed Reviews Prior to Quota Reset (`2027-01-01`)
- Blind audit @ `1fd9421` (captured in artifact `blind_3model_audit_1fd9421.md`).
- Full review rounds on `756d4a1` (3-model pre-commit gate) — caught `GIT_DIR` test leak, `--no-replace-objects`, `--ignore-submodules=none`, URL credential redaction, `--no-divider`, `diff.mnemonicPrefix=false`, duplicate JSON keys, `bool`-for-`int`.
- Batch B redo reviews — caught `ORDER BY` inside `count(*) OVER`, `asyncio.Lock` cancellation race, `LOCKED` period guard, `root-tests` lazy import for `pandas`/`google.auth`.

## Agreements with Model 1 (Gemini) & Model 2 (Claude) @ `fc5e350`
- `AUTO_10H` split, Migration `080` guard, `SESSION_SECRET`/`CSRF_SECRET` decoupling, session refresh, Drive download isolation, safe modal DOM, Migration `083`, dead `corePayrollFinal` removal, masked CSRF (BREACH), CTE structure (`082`, `084`).
- Verified Migrations `080`, `082`, `084` match canonical `vwPrelimReview.sql` at each commit; `exEmployeeAliasPreferredDisplay` (`018`) guarantees uniqueness for `pref_alias`.
- Verified `syncDaemon.py` disposes its daemon-level PG engine cleanly.

## Disagreements with Prior M1/M2 Conclusions @ `fc5e350`
- **C2 atomicity NOT complete:** see `M3-02`, `M3-05`, `M3-07`.
- **C3 team RBAC NOT complete:** see `M3-03`, `M3-04`, `M3-08`.
- **D2 parity NOT guaranteed:** see `M3-12`, `M3-14`.
- **D3 residual PG engines:** `ingest/mitaco/reader.py:227,292`, `syncEmployeePayroll.py:165`, `syncShiftTemplates.py:80` created standalone PG engines without explicit `dispose()` *(fixed in `3b0d839`).*

## Confirmed Findings (`M3-01`..`M3-16`) & Current Status @ `6092eba`
| ID | Severity | Status @ `6092eba` | Location & Evidence |
| --- | --- | --- | --- |
| `M3-01` | **P0** | **`BLOCKED`** *(GSheet freeze)* | `hr-attendance/src/common.py:109-129`, `ingestReviewedToMssql.py:529-559` — Legacy writers share `MSSQL_DB` without write guard *(Google Sheets edits forbidden by Founder).* |
| `M3-02` | **P0** | **`FIXED` (`136e1f9`)** | `app/db.py` `REPLACE_DRAFT` clears+inserts inside one savepoint, reloads surviving locked rows, sorts slot batches; migration `086` uses `fnShiftKey`. |
| `M3-03` | **P0** | **`FIXED` (`136e1f9`)** | `app/main.py` enforces single-team & non-`UNSCHEDULED`/non-empty `vwPrelimReview` scope across `edit-modal`, `edit-modal-save`, `/punches`, `/api/punches/propose`. |
| `M3-04` | **P0** | **`PARTIAL` (`136e1f9`, `ab61d22`)** | Validates `seen_punch_id`, `target_punch_id`, `ADD`-only `seen_add_adj`; migration `087` adds DB-side scope check (before idempotency replay), `hr_sched_emp` lock, full replay payload check, cross-day punch check. *(Residual: `p_actor_role` caller trust boundary across `45` of `57` pre-088 `SECURITY DEFINER` RPCs; `58` total post-088.)* |
| `M3-05` | **P1** | **`FIXED` (`136e1f9`)** | Migration `085` allows `'REPLACE_SCRATCH'` in `hr."fnRecordExcelImportBatch"`; `086` checks `[periodStart, periodStart+7)`. |
| `M3-06` | **P1** | **`FIXED` (`a6ba13f`)** | Migration `088` fixes `fnResolveUnresolvedScheduleEmployee` (omits generated `"aliasKey"`, uses `'IMPORT_LEARNED'`, qualifies `u."unresolvedId"`, catches `unique_violation`/`exclusion_violation`/`string_data_right_truncation`). |
| `M3-07` | **P1** | **`PARTIAL` (`136e1f9`, `ab61d22`)** | Advisory lock + same-tx key reload + `fnLockScheduleVersionForImport` (`086`) + `fnAddScheduleCell` day lock (`087`). *(Residual: `fnMoveScheduleCell` `046` lock order, `DateStyle` normalization across `086`+`087`, 2-conn PG concurrency test.)* |
| `M3-08` | **P1** | **`FIXED` (`a6ba13f`)** | Migration `088` + `vwPrelimReview.sql` change `UNSCHEDULED` default `scheduleGroup` from `'KHO_HANG'` to `'UNSCHEDULED'`; `app/db.py` maps `'UNSCHEDULED'` → `'Chưa xếp lịch'`. |
| `M3-09` | **P1** | **`PARTIAL` (`a6ba13f`, pending BRD sign-off)** | Migration `088` + `vwPrelimReview.sql` implement `BR-00.1` (`>960m` flag + excluded from `tab=good`), `BR-01.2` (`%TX%` exempt from 60m hard break), and `TX-10H` (`600m` floor / `480m` OT threshold for single-shift `%TX%` with `>=4` punches — **distinct from** the employee-level `AUTO_10H` rule for `PMK00018`/`PMK00062`). *(Formal written Founder BRD sign-off & `TX` raw-punch count follow-up still pending.)* |
| `M3-10` | **P1** | **`PARTIAL` (`a6ba13f`)** | Migration `088` adds `AFTER INSERT` trigger `trCorePunchBlockLockedPeriod` on `hr."corePunch"` (`LOCK TABLE corePayrollPeriod IN SHARE MODE`, `55000` on `LOCKED`, safe with `ON CONFLICT DO NOTHING`). *(Residual: `reader.py` quarantine of late locked-period punches deferred to E2b.)* |
| `M3-11` | **P1** | **`FIXED` (`136e1f9`)** | `ingest/mitaco/syncDaemon.py` now writes `status_code="FAILED"` (matches CHECK in `010:24`). |
| `M3-12` | **P1** | **`PARTIAL` (`3b0d839`)** | `.github/workflows/ci.yml:134` runs `tests/test_pg_integration.py`, `tests/test_batch_e1.py`, `tests/test_batch_e2.py` under `REQUIRE_LIVE_PG=1`. *(Residual: `tests/test_batch_e1.py:583,760,949` still call `skipTest()` on PG connection error even when `REQUIRE_LIVE_PG=1`.)* |
| `M3-13` | **P2** | **`FIXED` (`136e1f9`)** | `app/db.py:fetch_prelim_review` ignores Python-only `passReason` in `col_filters`. |
| `M3-14` | **P2** | **`PARTIAL` (`3b0d839`)** | `tests/test_portal_app.py` now passes valid `s.dev_user_email` CSRF tokens in RBAC `403` tests, asserts no `"CSRF"` in response, and asserts propose/decide RPCs are never called. *(Residual: parity-when-both-views-empty check and mocked `SAVEPOINT` still open.)* |
| `M3-15` | **P2** | **`OPEN`** | `payroll/recomputeAndVerify.py:82` reads `hr."vwPayrollCurrent"`, which in `009_payroll_rule_flags.sql:11-12` still reads retired `corePayrollFinal` (indirect dependency). |
| `M3-16` | **P2** | **`PARTIAL` (`3b0d839`)** | Pillow CVE-2026-137940 waiver comments updated to include `app/schedule_png.py` and `extractScheduleFromPic.py`. *(Residual: `hr-attendance/requirements.txt` still has unpinned `>=` dependencies.)* |

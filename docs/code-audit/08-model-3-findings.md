# 08 — Model 3 Findings (Codex — Architecture & Quality Assurance)

- **Model:** ChatGPT / Codex (`codex exec -s read-only`, `gpt-6.3-astra xhigh`)
- **Latest Backfill Audited:** `fc5e350` (covering `756d4a1..fc5e350`, 16 commits; `209,946` tokens, `2027-01-01 15:37 +07:00`)
- **Subsequent Commits Landed:** `136e1f9` (Batch E1, `DEC-AUDIT-E1-001`), `ab61d22` (Batch E1b / migration `087`, `DEC-AUDIT-E1B-001`)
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
- **D3 residual PG engines:** `ingest/mitaco/reader.py:227,292`, `syncEmployeePayroll.py:165`, `syncShiftTemplates.py:80` create standalone PG engines without explicit `dispose()`.

## Confirmed Findings (`M3-01`..`M3-16`) & Current Status @ `ab61d22`
| ID | Severity | Status @ `ab61d22` | Location & Evidence |
| --- | --- | --- | --- |
| `M3-01` | **P0** | **`BLOCKED`** *(GSheet freeze)* | `hr-attendance/src/common.py:109-129`, `ingestReviewedToMssql.py:529-559` — Legacy writers share `MSSQL_DB` without write guard *(Google Sheets edits forbidden by Founder).* |
| `M3-02` | **P0** | **`FIXED` (`136e1f9`)** | `app/db.py` `REPLACE_DRAFT` clears+inserts inside one savepoint, reloads surviving locked rows, sorts slot batches; migration `086` uses `fnShiftKey`. |
| `M3-03` | **P0** | **`FIXED` (`136e1f9`)** | `app/main.py` enforces single-team & non-`UNSCHEDULED`/non-empty `vwPrelimReview` scope across `edit-modal`, `edit-modal-save`, `/punches`, `/api/punches/propose`. |
| `M3-04` | **P0** | **`FIXED` (`136e1f9`, `ab61d22`)** | Validates `seen_punch_id`, `target_punch_id`, `ADD`-only `seen_add_adj`; migration `087` adds DB-side scope check (before idempotency replay), `hr_sched_emp` lock, full replay payload check, cross-day punch check. *(Residual: `p_actor_role` caller trust boundary across `45` of `57` `SECURITY DEFINER` RPCs.)* |
| `M3-05` | **P1** | **`FIXED` (`136e1f9`)** | Migration `085` allows `'REPLACE_SCRATCH'` in `hr."fnRecordExcelImportBatch"`; `086` checks `[periodStart, periodStart+7)`. |
| `M3-06` | **P1** | **`OPEN` (Batch E2)** | `014:28-32`, `049:344-351`, `schedule.html:378` — Saving new alias writes directly to generated column `aliasKey` and uses `HR_MAP` outside CHECK. |
| `M3-07` | **P1** | **`PARTIAL` (`136e1f9`, `ab61d22`)** | Advisory lock + same-tx key reload + `fnLockScheduleVersionForImport` (`086`) + `fnAddScheduleCell` day lock (`087`). *(Residual: `fnMoveScheduleCell` `046` lock order, `DateStyle` normalization across `086`+`087`, 2-conn PG concurrency test.)* |
| `M3-08` | **P1** | **`OPEN` (Batch E2)** | `vwPrelimReview.sql:299,327`, `069:285-304`, `075:54-65` — `UNSCHEDULED` always assigned `KHO_HANG`; single approve accepts it while bulk approve excludes it. |
| `M3-09` | **P1** | **`OPEN` (Batch E2, needs Founder BRD)** | `vwPrelimReview.sql:98,157-177`, BRD `:36,39,43` — Missing `>960m` warning, 60-min break exemption for TX, and TX floor with 4 punches. |
| `M3-10` | **P1** | **`OPEN` (Batch E2)** | `081:76-99`, `058:16-20,45-49`, `004:34-41` — Period LOCK checksum reads dynamic view; late MITA punches can still INSERT and change locked totals after checksum. |
| `M3-11` | **P1** | **`FIXED` (`136e1f9`)** | `ingest/mitaco/syncDaemon.py` now writes `status_code="FAILED"` (matches CHECK in `010:24`). |
| `M3-12` | **P1** | **`PARTIAL` (`ab61d22`)** | `.github/workflows/ci.yml:132` now runs `tests/test_pg_integration.py` + `tests/test_batch_e1.py` with `REQUIRE_LIVE_PG=1` (`DEMO002` + `DEMO_C1` seeded); other live PG tests remain for Batch E3. |
| `M3-13` | **P2** | **`FIXED` (`136e1f9`)** | `app/db.py:fetch_prelim_review` ignores Python-only `passReason` in `col_filters`. |
| `M3-14` | **P2** | **`OPEN` (Batch E3)** | `test_portal_app.py:74-106,375-381`, `test_batch_c2.py:26-35` — `403` assertion can pass due to missing CSRF; parity allows both views empty; `SAVEPOINT` is mocked. |
| `M3-15` | **P2** | **`OPEN` (Batch E3)** | `payroll/recomputeAndVerify.py:82` reads `hr."vwPayrollCurrent"`, which in `009_payroll_rule_flags.sql:11-12` still reads retired `corePayrollFinal` (indirect dependency). |
| `M3-16` | **P2** | **`OPEN` (Batch E3)** | `hr-attendance/requirements.txt:1-12`, `ci.yml:39-42`, `app/schedule_png.py:10` — Deps use `>=`; Pillow CVE waiver omits runtime PNG generation path. |

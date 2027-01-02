# 09 — Cross-Model Review (`6092eba`)

> **Status:** **`IN_PROGRESS`** — Batch E1 (`136e1f9`), E1b (`ab61d22`), and E2 (`a6ba13f`) shipped under Founder-approved bounded-loop waivers (`DEC-AUDIT-E1-001`, `DEC-AUDIT-E1B-001`, `DEC-AUDIT-E2-001`); E3 (`3b0d839`), gate `high`/`xhigh` (`0cf5de5`), docs sync (`d352605`), and gate `medium`/`high` (`6092eba`) shipped with **DUAL `PASS`** (no waiver). Do NOT mark audit `DONE` until ALL remaining **P0/P1 items** (`M3-01` P0 GSheet freeze, `M3-04` P0 `PARTIAL` `p_actor_role` trust boundary, `M3-07` P1 `PARTIAL` `046` lock order / `DateStyle` / 2-conn test, `M3-09` P1 `PARTIAL` BRD sign-off & `TX` raw-punch count, `M3-10` P1 `PARTIAL` `reader.py` quarantine, `M3-12` P1 `PARTIAL` `test_batch_e1.py` `skipTest`), open/partial P2s (`M3-14`, `M3-15`, `M3-16`), and remaining Model 3 batch coverage are resolved or formally waived.

## Historical Consensus Matrix (`1fd9421..fc5e350`, corrected @ `ab61d22`; prior rows retained)
| Finding ID | Model 1 (Gemini) | Model 2 (Claude) | Model 3 (Codex) | Final Decision |
| --- | --- | --- | --- | --- |
| `AUTO-10H-SPLIT` | Agree | Agree | Agree | Confirmed & Fixed (`3bbec4b`) |
| `AUTO-10H-EFFDATE` | Agree | Agree | Agree | Confirmed & Fixed (`3bbec4b`) |
| `TRUNCATED-BANNER` | Agree | Agree | Agree | Confirmed & Fixed (`3bbec4b`) |
| `DRIVE-PART-ISOLATION` | Agree | Agree | Agree | Confirmed & Fixed (`3bbec4b`) |
| `CONTIG-COUNT-ORDERBY` | Agree | Agree | Agree | Confirmed & Fixed (`3bbec4b`) |
| `TEST-GITDIR-ISOLATION` | Agree | Agree | Agree | Confirmed & Fixed (`756d4a1`) |
| `SESSION-SECRET-SPLIT` (`4b63aa3`) | Agree | Agree *(Claude `PASS`; `DEC-BATCH-C1-001`)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `LAZY-HEADER-FILTERS` (`f6d3f64`) | Agree | Agree *(Claude `PASS`; `DEC-BATCH-C4-001`)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `SINGLE-PASS-PUNCH-AGG` (`59978ff`) | Agree | Agree *(Claude `PASS`; `DEC-BATCH-C5-001`)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `MIGRATION-083` (`b398adb`) | Agree | Agree *(Claude PASS)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `DEAD-PAYROLL-CLEANUP` (`f9ae355`) | Agree | Agree *(Claude PASS)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `PERF-P1P2-GZIP-MASKED-CSRF` (`08a2c94`) | Agree | Agree *(Claude PASS)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `PERF-P3-PREF-ALIAS-084` (`fc5e350`) | Agree | Agree *(Claude PASS)* | Agree *(backfill `fc5e350`)* | Confirmed & Fixed |
| `ATOMIC-SCRATCH-IMPORT` (`69f8458`) | Agree | Agree | Disagree (`M3-02,05,07`) | **Addressed in `136e1f9` / `ab61d22`** *(residuals tracked)* |
| `TEAM-SCOPE-RBAC` (`5d5fbc3`) | Agree | Agree | Disagree (`M3-03,04,08`) | **`M3-03` & `M3-08` fixed (`136e1f9`/`a6ba13f`); `M3-04` partial (`p_actor_role` trust boundary residual)** |
| `D2-PARITY-AND-CI` (`5a2b81e`) | Agree | Agree *(noted parity/CI)* | Disagree (`M3-12,14`) | **`M3-12` partial (`3b0d839`: `test_batch_e1.py` `skipTest` residual); `M3-14` partial (`3b0d839`: CSRF/RBAC fixed; parity-empty & mocked `SAVEPOINT` open)** |
| `D3-ENGINE-DISPOSE` (`84b26cc`) | Agree | Agree | Partial (`reader.py`, etc.) | **`dispose()` fixed in `3b0d839` (`reader.py`, `syncEmployeePayroll.py`, `syncShiftTemplates.py`)** |

## Batch E1..E3 & Gate Cross-Model Summary (`136e1f9..6092eba`)
| Commit | Scope | Claude | Codex | Decision |
| --- | --- | --- | --- | --- |
| `136e1f9` | Batch E1 (`M3-02..05, 11, 13`, migrations `085`/`086`) | `PASS` | `FAIL` (`xhigh`, *out-of-scope RPCs deferred to E1b*) | Shipped via `DEC-AUDIT-E1-001` (`23/23 OK`) |
| `ab61d22` | Batch E1b (migration `087`, `vwShiftEffectiveHistory`, CI PG18) | `PASS` | `FAIL` (`xhigh`, *pre-existing `p_actor_role`, `046` lock, `DateStyle`, 2-conn test*) | Shipped via `DEC-AUDIT-E1B-001` (`24/24 REQUIRE_LIVE_PG=1 OK`) |
| `0cf5de5` | Gate FinOps (`high` docs-only, `xhigh` otherwise) | `PASS` | `PASS` (`xhigh`) | Shipped (DUAL `PASS`, `19/19 OK`) |
| `d352605` | Audit docs sync @ `0cf5de5` | `PASS` | `PASS` (`high`) | Shipped (DUAL `PASS`) |
| `a6ba13f` | Batch E2 (`M3-06, 08, 09, 10`, migration `088`) | *(no receipt on `4c062e13`; prior round `7d0791b1`: `PASS`)* | *(no receipt on `4c062e13`; prior round `7d0791b1`: `FAIL` `xhigh`)* | Shipped via `DEC-AUDIT-E2-001` (`parent=d352605`, `tree=4c062e13`, live PG18 `4/4 OK`; deferred `reader.py` quarantine, `UNSCHEDULED` counter, `TX` raw-punch count to E2b) |
| `3b0d839` | Batch E3 (`D3` `dispose()`, `M3-12, 14, 16`) | `PASS` | `PASS` (`xhigh`) | Shipped (DUAL `PASS`, `24/24 OK`) |
| `6092eba` | Gate effort update (`medium` docs-only, `high` otherwise) | `PASS` | `PASS` (`xhigh`, `parent=3b0d839`, `tree=8f799b7`) | Shipped (DUAL `PASS`, `19/19 OK`) |

## Phase-by-Phase 3-Model Status @ `6092eba`
| Phase | Status | Blocker |
| --- | --- | --- |
| 1 — Discovery & Coverage | `PARTIAL` | M1+M2 `246/246`; M3 backfilled `756d4a1..fc5e350` + reviewed `136e1f9, ab61d22, 0cf5de5, d352605, 3b0d839, 6092eba` *(E2 `a6ba13f` waived on `4c062e13` via `DEC-AUDIT-E2-001`)* |
| 2 — Deep Technical Audit | `IN_PROGRESS` | `M3-01` blocked (GSheet freeze); `M3-04, 07, 09, 10, 12, 14, 16` partial; `M3-15` open |
| 3 — Rule Traceability | `IN_PROGRESS` | `M3-09` & `M3-10` implemented in `088` (`a6ba13f`); `M3-09` awaits formal Founder BRD sign-off |
| 4 — Findings & Evidence | `IN_PROGRESS` | `M3-01..16` tracked in `08-model-3-findings.md` (`M3-15` confirmed indirect `corePayrollFinal` dep via `vwPayrollCurrent`) |
| 5 — Cross-Model Review | `IN_PROGRESS` | Disagreements preserved above; waivers pinned per commit |
| 6 — Optimization | `IN_PROGRESS` | P1–P3 perf + E1/E1b/E2/E3 + gate `6092eba` shipped |
| 7 — Benchmarks | `IN_PROGRESS` | Measured in `14-before-after-benchmarks.md` |
| 8 — Regression | `IN_PROGRESS` | `24/24` `test_batch_e1+c2+c3`, `4/4` `test_batch_e2` (`REQUIRE_LIVE_PG=1`), `19/19` `test_review_receipt.py`, `33/33` `hr-attendance`, `17/17` portal-gate root unit tests; prior full root `unittest` (`95/97` @ `f9ae355`, 2 live `2026-12-28` HR-lock errors) NOT yet re-run |

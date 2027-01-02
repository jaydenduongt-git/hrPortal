# 09 — Cross-Model Review (`ab61d22`)

> **Status:** **`IN_PROGRESS`** — Batch E1 (`136e1f9`) and Batch E1b (`ab61d22`) shipped under Founder-approved bounded-loop waivers (`DEC-AUDIT-E1-001`, `DEC-AUDIT-E1B-001`); Batch E2 & E3 open. Do NOT mark audit `DONE` until remaining **P0/P1 items (including `M3-01` P0)** are fixed or formally waived.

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
| `TEAM-SCOPE-RBAC` (`5d5fbc3`) | Agree | Agree | Disagree (`M3-03,04,08`) | **`M3-03,04` fixed (`136e1f9`/`ab61d22`); `M3-08` open (E2)** |
| `D2-PARITY-AND-CI` (`5a2b81e`) | Agree | Agree *(noted parity/CI)* | Disagree (`M3-12,14`) | **`M3-12` partial (`ab61d22`); `M3-14` open (E3)** |
| `D3-ENGINE-DISPOSE` (`84b26cc`) | Agree | Agree | Partial (`reader.py`, etc.) | **Follow-up `dispose()` open (E3)** |

## Batch E1 & E1b Cross-Model Summary (`136e1f9`, `ab61d22`)
| Commit | Scope | Claude | Codex (`xhigh`) | Decision |
| --- | --- | --- | --- | --- |
| `136e1f9` | Batch E1 (`M3-02..05, 11, 13`, migrations `085`/`086`) | `PASS` | `FAIL` *(out-of-scope RPCs deferred to E1b)* | Shipped via `DEC-AUDIT-E1-001` (`23/23 OK`) |
| `ab61d22` | Batch E1b (migration `087`, `vwShiftEffectiveHistory`, CI PG18) | `PASS` | `FAIL` *(pre-existing `p_actor_role`, `046` lock, `DateStyle`, 2-conn test)* | Shipped via `DEC-AUDIT-E1B-001` (`24/24 REQUIRE_LIVE_PG=1 OK`) |

## Phase-by-Phase 3-Model Status @ `ab61d22`
| Phase | Status | Blocker |
| --- | --- | --- |
| 1 — Discovery & Coverage | `PARTIAL` | M1+M2 `246/246`; M3 backfilled `756d4a1..fc5e350` + reviewed `136e1f9`, `ab61d22` |
| 2 — Deep Technical Audit | `IN_PROGRESS` | `M3-01` blocked (GSheet freeze); `M3-06, 08, 09, 10` open (E2) |
| 3 — Rule Traceability | `IN_PROGRESS` | `M3-09` awaits Founder BRD confirmation; `M3-10` open |
| 4 — Findings & Evidence | `IN_PROGRESS` | `M3-01..16` tracked in `08-model-3-findings.md` (`M3-15` confirmed indirect `corePayrollFinal` dep via `vwPayrollCurrent`) |
| 5 — Cross-Model Review | `IN_PROGRESS` | Disagreements preserved above; waivers pinned per commit |
| 6 — Optimization | `IN_PROGRESS` | P1–P3 perf + E1/E1b shipped; E2 & E3 remaining |
| 7 — Benchmarks | `IN_PROGRESS` | Measured in `14-before-after-benchmarks.md` |
| 8 — Regression | `IN_PROGRESS` | Local runs @ `ab61d22`: `24/24` `test_batch_e1+c2+c3` (`REQUIRE_LIVE_PG=1`), `33/33` `hr-attendance`, `17/17` portal-gate root unit tests (`18/18` `test_review_receipt.py` @ `ab61d22`, `19/19` @ `0cf5de5`); prior full root `unittest` (`95/97` @ `f9ae355`) not yet re-run; `M3-12` partial, `M3-14` open |

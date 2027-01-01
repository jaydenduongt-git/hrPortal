# Code Audit Progress Tracker — `hrPortal @ 08a2c94`

> Persistent, resumable tracker per Section 11 & 13. Never mark a batch or model `DONE` without actual execution evidence.

## Session Metadata
- **Baseline Git Commit:** `08a2c94` (`origin/main`; initial discovery baseline `59978ff`)
- **Date:** `2027-01-01`
- **Model 1 (Business Logic & Correctness):** Gemini (Antigravity) — **Available**
- **Model 2 (Performance & Code Optimization):** Claude Code (`claude` CLI) — **Available** *(login expires `2027-01-07..10`)*
- **Model 3 (Architecture & Quality Assurance):** ChatGPT / Codex (`codex exec -s read-only`) — **`UNAVAILABLE` (quota resets `1:09 PM` local time)**

## Phase Status
| Phase | Status | Evidence / Blocker |
| --- | --- | --- |
| Phase 1 — Discovery & Coverage | `IN_PROGRESS` (Model 1+2 done) | `247` tracked files (`79,801` lines) inventoried; baselines captured |
| Phase 2 — Deep Technical Audit | `IN_PROGRESS` | Model 1+2 complete (`246/246` in-scope); Model 3 blocked until `13:09` |
| Phase 3 — Rule Traceability | `IN_PROGRESS` | Core BRD rules mapped (`04`, `05`) |
| Phase 4 — Findings & Evidence | `IN_PROGRESS` | Verified findings from `1fd9421` + `756d4a1..f9ae355` captured |
| Phase 5 — Cross-Model Review | `BLOCKED` | Requires Model 3 (`codex`) quota reset at `13:09` |
| Phase 6 — Optimization & Refactoring | `IN_PROGRESS` | Batches B, C1–C5, D1–D3, Migration `083`, `corePayrollFinal` dead-code cleanup shipped (`3bbec4b..f9ae355`) |
| Phase 7 — Before/After Benchmarks | `IN_PROGRESS` | Real C4 (`-93.6% THEAD`) & C5 (`-36.4% exec`) recorded |
| Phase 8 — Regression Testing | `IN_PROGRESS` | `18/18` gate, `33/33` `hr-attendance`, `21/21` `test_portal_app`, `95/97` root `unittest` (`2` errors due to live PG `2026-12-28` HR-locked day) |

## Review Batches Queue (247 tracked files)
| Batch | Scope | Files | Model 1 | Model 2 | Model 3 | Status |
| --- | --- | ---: | --- | --- | --- | --- |
| B1 | `app/*.py` (Backend) | 7 | `DONE` | `PARTIAL` | `BLOCKED` (13:09) | `IN_PROGRESS` |
| B2 | `payroll/*.py` + `db/views/vwPrelimReview.sql` | 3 | `DONE` | `DONE` | `PARTIAL` | `IN_PROGRESS` |
| B3 | `scripts/*.py`, `scripts/tests/*`, `.githooks/`, `.github/` | 9 | `DONE` | `DONE` | `DONE` @ `756d4a1` | `DONE` |
| B4 | `app/templates/*.html` + `app/static/*` | 58 | `DONE` | `DONE` | `PENDING` (13:09) | `IN_PROGRESS` |
| B5 | `ingest/` + `hr-attendance/src/` *(excl. dirty `syncDailyReviewGsheet.py`)* | 19 (+1 excl) | `DONE` | `DONE` | `PENDING` (13:09) | `IN_PROGRESS` |
| B6 | `db/migrations/*.sql` + `db/` | 84 | `DONE` | `DONE` | `PENDING` (13:09) | `IN_PROGRESS` |
| B7 | `tests/` + `hr-attendance/tests/` | 17 | `DONE` | `DONE` | `PENDING` (13:09) | `IN_PROGRESS` |
| B8 | `docs/`, `hr-attendance/docs/`, `requirements/`, root, `hr-attendance/` config | 49 | `DONE` | `DONE` | `PENDING` (13:09) | `IN_PROGRESS` |

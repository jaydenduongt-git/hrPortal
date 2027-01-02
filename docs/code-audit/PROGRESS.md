# Code Audit Progress Tracker — `hrPortal @ ab61d22`

> Persistent, resumable tracker per Section 11 & 13. Never mark a batch or model `DONE` without actual execution evidence.

## Session Metadata
- **Latest Pushed Commit:** `0cf5de5` (`origin/main`; latest audited code commit: `ab61d22`; prior backfill baseline `fc5e350`, initial discovery baseline `59978ff`)
- **Date:** `2027-01-02 09:00 +07:00`
- **Model 1 (Business Logic & Correctness):** Gemini (Antigravity) — **Available**
- **Model 2 (Performance & Code Optimization):** Claude Code (`claude` CLI) — **Available** *(login expires `2027-01-07..10`)*
- **Model 3 (Architecture & Quality Assurance):** ChatGPT / Codex (`codex exec -s read-only`, `gpt-6.3-astra xhigh/high`) — **ONLINE** *(backfilled `756d4a1..fc5e350`; reviewed `136e1f9`, `ab61d22`)*

## Phase Status
| Phase | Status | Evidence / Blocker |
| --- | --- | --- |
| Phase 1 — Discovery & Coverage | `PARTIAL` | M1+M2 `246/246` in-scope; M3 reviewed `756d4a1..fc5e350` + `136e1f9` + `ab61d22` |
| Phase 2 — Deep Technical Audit | `IN_PROGRESS` | `M3-02..05, 11, 13` fixed; `M3-01` blocked (GSheet freeze); `M3-06, 08, 09, 10` open (E2) |
| Phase 3 — Rule Traceability | `IN_PROGRESS` | `M3-09` awaits Founder BRD confirmation; `M3-10` open |
| Phase 4 — Findings & Evidence | `IN_PROGRESS` | `06`, `07`, `08` persisted; `M3-15` confirmed `OPEN` (indirect `corePayrollFinal` dep via `vwPayrollCurrent`, `009:11-12`) |
| Phase 5 — Cross-Model Review | `IN_PROGRESS` | Updated in `09-cross-model-review.md` (disagreements & waivers preserved) |
| Phase 6 — Optimization & Refactoring | `IN_PROGRESS` | `B`, `C1–C5`, `D1–D3`, `083`, payroll cleanup, `P1–P3` (`084`), **E1 (`136e1f9`)**, **E1b (`ab61d22`)** shipped; E2/E3 pending |
| Phase 7 — Before/After Benchmarks | `IN_PROGRESS` | C4, C5, P1+P2, P3 (`084`) measured & recorded in `14-before-after-benchmarks.md` |
| Phase 8 — Regression Testing | `IN_PROGRESS` | Local targeted runs @ `ab61d22`: `24/24` `test_batch_e1+c2+c3` (`REQUIRE_LIVE_PG=1`), `33/33` `hr-attendance`, `17/17` portal-gate root unit tests (`18/18` `test_review_receipt.py` @ `ab61d22`, `19/19` @ `0cf5de5`); prior full root `unittest` (`95/97` @ `f9ae355`, 2 live `2026-12-28` HR-lock errors) NOT yet re-run; `M3-12` partial (`ci.yml:132`), `M3-14` open |

## Review Batches Queue (baseline `247` tracked files @ `59978ff`; **`274` tracked files @ `0cf5de5`**)
> Per-batch counts below reflect the `59978ff` baseline except B6 (`db/`: `89` files, `88` in `db/migrations/` + `1` seed; excl. `db/views/vwPrelimReview.sql` counted in B2) and B7 (`tests/` + `hr-attendance/tests/`: `20` files) recounted @ `0cf5de5`.

| Batch | Scope | Files | Model 1 | Model 2 | Model 3 | Status |
| --- | --- | ---: | --- | --- | --- | --- |
| B1 | `app/*.py` (Backend) | 7 | `DONE` | `DONE` | `PARTIAL` *(backfill + E1/E1b)* | `IN_PROGRESS` |
| B2 | `payroll/*.py` + `db/views/vwPrelimReview.sql` | 3 | `DONE` | `DONE` | `PARTIAL` | `IN_PROGRESS` |
| B3 | `scripts/*.py`, `scripts/tests/*`, `.githooks/`, `.github/` | 9 | `DONE` | `DONE` | `DONE` @ `756d4a1` *(+ `ci.yml` @ `ab61d22`, `review_receipt.py` @ `0cf5de5`)* | `DONE` |
| B4 | `app/templates/*.html` + `app/static/*` | 58 | `DONE` | `DONE` | `PARTIAL` *(2 templates + 1 static substantive; rest pending)* | `IN_PROGRESS` |
| B5 | `ingest/` + `hr-attendance/src/` *(excl. dirty `syncDailyReviewGsheet.py`)* | 19 (+1 excl) | `DONE` | `DONE` | `PARTIAL` *(`M3-01, 11`)* | `IN_PROGRESS` |
| B6 | `db/` (`88` in `db/migrations/*.sql` + `1` seed; excl. `vwPrelimReview.sql` in B2) | 89 | `DONE` | `DONE` | `PARTIAL` *(`083–087`)* | `IN_PROGRESS` |
| B7 | `tests/` + `hr-attendance/tests/` | 20 | `DONE` | `DONE` | `PARTIAL` *(`E1/E1b`, `M3-12, 14`)* | `IN_PROGRESS` |
| B8 | `docs/`, `hr-attendance/docs/`, `requirements/`, root, `hr-attendance/` config | 49 | `DONE` | `DONE` | `PARTIAL` *(`M3-16`)* | `IN_PROGRESS` |

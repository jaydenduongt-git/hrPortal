# 02 — Codebase Inventory (`hrPortal @ 59978ff`)

> Source: `git ls-files` at commit `59978ff` (`247` tracked files, `79,801` lines).

| Module | Files | Lines | Primary Role |
| --- | ---: | ---: | --- |
| Backend (`app/*.py`) | 7 | 13,614 | FastAPI routes, auth, DB access (`vw*`/`fn*`), PNG/Drive helpers |
| Frontend (`app/templates/*.html`) | 43 | 5,636 | Jinja2 HTML templates (strict CSP: `0` inline `style=`) |
| Frontend (`app/static/*`) | 15 | 12,919 | CSS/JS static assets (`immutable` cache) |
| Business Calc (`payroll/`) | 2 | 572 | Pure-Python reference payroll engine |
| ETL / Ingest (`ingest/`) | 9 | 3,469 | `MITACOSQL` read-only sync daemon & helpers |
| ETL / Legacy (`hr-attendance/src/`) | 11 | 5,456 | Drive Excel extractor & attendance CLI scripts |
| SQL Migrations (`db/migrations/`) | 83 | 26,223 | Schema, RBAC, views, functions (`001..082`) |
| SQL Views SSOT (`db/views/`) | 1 | 443 | Canonical `hr."vwPrelimReview"` |
| SQL Other (`db/`) | 1 | 40 | Auxiliary SQL |
| Ops / Gate Scripts (`scripts/`) | 2 | 1,102 | `review_receipt.py`, `portal_pre_push_check.py` |
| CI & Git Hooks (`.githooks/`, `.github/`) | 6 | 179 | Pre-commit / pre-merge / commit-msg / pre-push / CI |
| Config / Deps (`requirements/`) | 5 | 36 | Pinned Python requirements |
| Tests (`tests/`) | 13 | 3,129 | Portal, integration, Batch B/C regression tests |
| Tests (`scripts/tests/`) | 1 | 449 | Adversarial gate unit tests (`18/18 OK`) |
| Tests (`hr-attendance/tests/`) | 4 | 1,155 | Attendance/Drive extractor unit tests (`34/34 OK`) |
| Config/Other (`hr-attendance/`) | 24 | 3,979 | `Makefile` & supporting configs |
| Docs (`docs/`) | 4 | 345 | Architecture, UI standard, audit docs |
| Docs (`hr-attendance/docs/`) | 6 | 878 | BRD & GCP architecture docs |
| Root Config & Docs | 10 | 178 | `AGENTS.md`, `compose.yaml`, root metadata |
| **TOTAL** | **247** | **79,801** | |

## Exclusions & Documented Reasons
| Item | Reason |
| --- | --- |
| `hr-attendance/src/syncDailyReviewGsheet.py` | Pre-existing local dirty file; explicitly excluded per `AGENTS.md` §1. |
| `hr-attendance/.venv/`, `__pycache__/`, caches | Generated environment/bytecode artifacts (not source code). |
| `.git/`, `.git/review-receipts/`, `.git/review-waivers.json` | Git internals & local operator-attested receipts/waivers. |
| `MITACOSQL` | External read-only SQL Server database; never modified. |
| External `dbt` repos | Not part of `hrPortal` (`0` `dbt_project.yml` files). |

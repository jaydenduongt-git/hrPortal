# 03 — Audit Coverage Matrix (`hrPortal @ 59978ff`)

> **Strict distinction:** `Auto` = automated checks (`git ls-files`, `py_compile`, `ruff F821,E9`, CSP, grant, `SECURITY DEFINER`). `Subst` = substantive code review by the named model. Never inflate substantive coverage.

| Module | Total files | Model 1 (Gemini) | Model 2 (Claude) | Model 3 (Codex) | Full 3-Model Subst Coverage |
| --- | ---: | --- | --- | --- | ---: |
| Backend (`app/*.py`) | 7 | 7 Subst / 7 Auto | 7 Subst | 5 Subst (`1fd9421` + partial) | 71% |
| Frontend (`app/templates/*.html`) | 43 | 4 Subst / 43 Auto | 4 Subst | 2 Subst | 9% |
| Frontend (`app/static/*`) | 15 | 2 Subst / 15 Auto | 2 Subst | 1 Subst | 13% |
| Business Calc (`payroll/`) | 2 | 2 Subst / 2 Auto | 2 Subst | 2 Subst | 100% |
| ETL / Ingest (`ingest/`) | 9 | 1 Subst / 9 Auto | 1 Subst | 1 Subst | 11% |
| ETL / Legacy (`hr-attendance/src/`) | 11 | 2 Subst / 11 Auto | 2 Subst | 2 Subst | 18% |
| SQL Migrations (`db/migrations/`) | 83 | 10 Subst / 83 Auto | 10 Subst | 8 Subst | 10% |
| SQL Views SSOT (`db/views/`) | 1 | 1 Subst / 1 Auto | 1 Subst | 1 Subst | 100% |
| SQL Other (`db/`) | 1 | 0 Subst / 1 Auto | 0 Subst | 0 Subst | 0% |
| Ops / Gate Scripts (`scripts/`) | 2 | 2 Subst / 2 Auto | 2 Subst | 2 Subst | 100% |
| CI & Git Hooks (`.githooks/`, `.github/`) | 6 | 6 Subst / 6 Auto | 6 Subst | 6 Subst | 100% |
| Config / Deps (`requirements/`) | 5 | 5 Subst / 5 Auto | 5 Subst | 5 Subst | 100% |
| Tests (`tests/`) | 13 | 6 Subst / 13 Auto | 6 Subst | 2 Subst | 15% |
| Tests (`scripts/tests/`) | 1 | 1 Subst / 1 Auto | 1 Subst | 1 Subst | 100% |
| Tests (`hr-attendance/tests/`) | 4 | 0 Subst / 4 Auto | 0 Subst | 0 Subst | 0% |
| Config/Other (`hr-attendance/`) | 24 | 0 Subst / 24 Auto | 0 Subst | 0 Subst | 0% |
| Docs (`docs/`) | 4 | 0 Subst / 4 Auto | 0 Subst | 0 Subst | 0% |
| Docs (`hr-attendance/docs/`) | 6 | 2 Subst / 6 Auto | 2 Subst | 2 Subst | 33% |
| Root Config & Docs | 10 | 1 Subst / 10 Auto | 1 Subst | 1 Subst | 10% |
| **TOTAL** | **247** | **52 Subst / 247 Auto** | **52 Subst** | **41 Subst** | **16.6% Subst / 100% Auto** |

> **Blocker:** Model 3 (`codex`) hit OpenAI usage limit (resets at `1:09 PM` local time on `2027-01-01`). Complete batches B4–B8 with all 3 models once Codex quota resets.

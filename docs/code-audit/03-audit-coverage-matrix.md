# 03 — Audit Coverage Matrix (`hrPortal @ 59978ff`)

> **Strict distinction:** `Auto` = automated checks (`git ls-files`, `py_compile`, `ruff F821,E9`, CSP, grant, `SECURITY DEFINER`). `Subst` = substantive code review by the named model. Never inflate substantive coverage.

| Module | Total files | Model 1 (Gemini) | Model 2 (Claude) | Model 3 (Codex) | Full 3-Model Subst Coverage |
| --- | ---: | --- | --- | --- | ---: |
| Backend (`app/*.py`) | 7 | 7 Subst / 7 Auto | 7 Subst | 5 Subst (`1fd9421` + partial) | 71% (M1+M2 100%) |
| Frontend (`app/templates/*.html`) | 43 | 43 Subst / 43 Auto | 43 Subst | 2 Subst | 5% (M1+M2 100%) |
| Frontend (`app/static/*`) | 15 | 15 Subst / 15 Auto | 15 Subst | 1 Subst | 7% (M1+M2 100%) |
| Business Calc (`payroll/`) | 2 | 2 Subst / 2 Auto | 2 Subst | 2 Subst | 100% |
| ETL / Ingest (`ingest/`) | 9 | 9 Subst / 9 Auto | 9 Subst | 1 Subst | 11% (M1+M2 100%) |
| ETL / Legacy (`hr-attendance/src/`) | 11 *(1 excl)* | 10 Subst / 10 Auto | 10 Subst | 2 Subst | 18% (M1+M2 100% in-scope) |
| SQL Migrations (`db/migrations/`) | 83 | 83 Subst / 83 Auto | 83 Subst | 8 Subst | 10% (M1+M2 100%) |
| SQL Views SSOT (`db/views/`) | 1 | 1 Subst / 1 Auto | 1 Subst | 1 Subst | 100% |
| SQL Other (`db/`) | 1 | 1 Subst / 1 Auto | 1 Subst | 0 Subst | 0% (M1+M2 100%) |
| Ops / Gate Scripts (`scripts/`) | 2 | 2 Subst / 2 Auto | 2 Subst | 2 Subst | 100% |
| CI & Git Hooks (`.githooks/`, `.github/`) | 6 | 6 Subst / 6 Auto | 6 Subst | 6 Subst | 100% |
| Config / Deps (`requirements/`) | 5 | 5 Subst / 5 Auto | 5 Subst | 5 Subst | 100% |
| Tests (`tests/`) | 13 | 13 Subst / 13 Auto | 13 Subst | 2 Subst | 15% (M1+M2 100%) |
| Tests (`scripts/tests/`) | 1 | 1 Subst / 1 Auto | 1 Subst | 1 Subst | 100% |
| Tests (`hr-attendance/tests/`) | 4 | 4 Subst / 4 Auto | 4 Subst | 0 Subst | 0% (M1+M2 100%) |
| Config/Other (`hr-attendance/`) | 24 | 24 Subst / 24 Auto | 24 Subst | 0 Subst | 0% (M1+M2 100%) |
| Docs (`docs/`) | 4 | 4 Subst / 4 Auto | 4 Subst | 0 Subst | 0% (M1+M2 100%) |
| Docs (`hr-attendance/docs/`) | 6 | 6 Subst / 6 Auto | 6 Subst | 2 Subst | 33% (M1+M2 100%) |
| Root Config & Docs | 10 | 10 Subst / 10 Auto | 10 Subst | 1 Subst | 10% (M1+M2 100%) |
| **TOTAL (in-scope: 246 / 247)** | **247** | **246 Subst / 246 Auto** | **246 Subst** | **41 Subst** | **16.7% full 3-model / 100% M1+M2 in-scope** |

> **Blocker:** Model 3 (`codex`) hit OpenAI usage limit (resets at **`1:09 PM`** local time on `2027-01-01`). Once Codex resets, run Model 3 on `3bbec4b..7f2bb4c` and Batches B4–B8 to achieve 100% full 3-model substantive coverage and complete `09-cross-model-review.md`.

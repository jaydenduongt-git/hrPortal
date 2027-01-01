# 15 — Regression Test Results (`f9ae355`)

| Suite | Result | Duration |
| --- | --- | ---: |
| `scripts/tests/test_review_receipt.py` | **`18/18 OK`** | `3.398s` |
| `scripts/portal_pre_push_check.py` (ruff, py_compile, CSP, BRD, grants, SECDEF, 17 root tests, 13 smoke routes) | **PASS** | — |
| `make -C hr-attendance check` *(after removing empty `test_smoke.py`)* | **`33/33 OK`** | `0.607s` |
| `unittest discover -s tests -v` | **`95/97 OK`** *(2 errors: live PG `2026-12-28` HR-locked)* | `4.380s` |
| `tests/test_portal_app.py` *(included above)* | **`21/21 OK`** *(exact cross-view parity fixed in `5a2b81e`)* | `2.065s` |
| `tests/test_audit_d3_lifecycle.py` *(included above)* | **`2/2 OK`** | `0.010s` |
| `tests/test_migration_083.py` *(included above)* | **`1/1 OK`** | `0.149s` |
| `tests/test_sync_employee_payroll.py` *(included above)* | **`5/5 OK`** *(incl. `sync_payroll=True` fail-closed)* | — |

## Live State Errors (Not Code Regressions)
- `test_pg_integration.py::test_branch_shift_catalog_blocks_cross_cn_add`: `2026-12-28` is currently `LOCKED` by HR in local `pmk_hr_local` (`ObjectNotInPrerequisiteState`).
- `test_pg_integration.py::test_interactive_schedule_cell_edit_and_cross_branch_lock`: same live `2026-12-28` HR lock.

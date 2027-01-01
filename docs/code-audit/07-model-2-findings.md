# 07 — Model 2 Findings (Claude Code — Performance & Code Optimization)

- **Model:** Claude Code (`claude -p --permission-mode plan`) · **Login expires:** `2027-01-07..10`
- **Status:** Completed reviews on `1fd9421` and diffs `756d4a1..59978ff`.

## Key Verified Catches (Fixed)
- Caught `get_engine(settings)` signature bug in `app/auth.py` (would cause 503 outage in `iap` mode) — fixed in `69f8458`.
- Caught `IntegrityError` vs `DBAPIError` SQLSTATE (`55000`, `22023`, `P0002`) in `commit_drive_excel_import_atomic` — fixed in `69f8458`.
- Caught `'LOCKED'` exclusion risk in `unscheduled_punches` — reverted in `3bbec4b`.
- Caught `except Exception` swallowing `AssertionError` in `tests/test_batch_b_regression.py` — fixed in `3bbec4b`.

## Open Non-Blocking Nits Recorded for Later Batches
- `app/main.py:3975-3977`: still compares `role_code` directly instead of calling `team_scope_group()`.
- `app/auth.py`: session `isActive` DB lookup runs per request on `pool_size=2, max_overflow=0` — consider 30–60s TTL cache under load.
- `app/main.py` lazy filter partial: still runs counts query and `limit=1` row query on dropdown open; unused `selected` query param.
- `db/views/vwPrelimReview.sql`: `NULL` `effectivePunchDate` edge case in `punch_grouped` (`punchTsArr[n]` vs `max()`).

# 12 — Optimization Plan

## Completed (`756d4a1..59978ff`)
- P0: 3-model pre-commit gate (`756d4a1`), `AUTO_10H` math & effective date (`3bbec4b`), atomic Drive import & live session `isActive` (`69f8458`).
- P1: Decoupled `SESSION_SECRET` & bucketed `LOCK` checksum (`4b63aa3`), `team_scope_group` SSOT & `export.csv` scoping (`5d5fbc3`).
- P2: Lazy header filter dropdowns (`f6d3f64`), single-pass `punch_grouped` CTE (`59978ff`).

## Next Batches (Recommended After Codex Quota Resets at `13:09`)
- **P2:** Dedicated `fetch_prelim_filter_column_options` helper (skip redundant counts + `limit=1` query on dropdown open); optional 30–60s TTL cache on `fetch_portal_user_status`.
- **P2:** Date-filtered `fnPrelimReviewRange(date_from, date_to)` or materialized `corePrelimDay` for 10×–100× punch history scale.
- **P3:** Split `app/db.py` (6,454 lines) and `app/main.py` (5,870 lines) into focused feature modules; unify `DEFAULT_FIXED_10H_EMPLOYEES` with `coreBrdEmployeeOverride`.
- **P4:** Fix 2 stale local-seed assertions in `tests/test_portal_app.py`; clean unused `selected` query param in filter partial.

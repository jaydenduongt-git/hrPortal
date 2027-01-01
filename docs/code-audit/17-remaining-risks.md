# 17 — Remaining Risks

1. **Codex (Model 3) deferred reviews:** Commits `3bbec4b..59978ff` shipped with Claude `PASS` + Founder waivers while Codex quota was exhausted (`resets 1:09 PM`). Re-run Codex read-only review after `13:09`.
2. **Claude CLI auth expiry:** Renew `claude auth login` before `2027-01-07..10`.
3. **Production `SESSION_SECRET`:** Must be provisioned in Secret Manager & Cloud Run env before deploying `AUTH_MODE=iap`.
4. **Full-history punch scan at 10×/100× scale:** `punch_agg` still scans all `7,172` punches per view call (`41.5 ms` single-day today; theoretical projection warrants date-parameterized function or `corePrelimDay` before 100× growth).
5. **Dual `AUTO_10H` source:** `payroll/engine.py` hardcoded list vs `coreBrdEmployeeOverride`.
6. **Module size:** `app/db.py` (6,454 lines) and `app/main.py` (5,870 lines) remain large monoliths.
7. **2 pre-existing `tests/test_portal_app.py` failures** on local seed data (`emp_cnt = 18 < 55`).

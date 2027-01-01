# 13 — Impact Analysis

- **DB views:** Migrations `080` and `082` use `CREATE OR REPLACE VIEW` preserving exact column order, names, and types across all dependent views and GRANTs.
- **Security:** `SESSION_SECRET` separation invalidates existing session cookies once on deploy (must be added to Secret Manager & Cloud Run env before `AUTH_MODE=iap` rollout).
- **Frontend:** `prelim-bulk.js?v=23` cache-busted in `app/templates/base.html`; `0` inline `style=` across all 43 templates.
- **Unchanged boundaries:** `MITACOSQL` read-only, `hr-attendance/src/syncDailyReviewGsheet.py` untouched.

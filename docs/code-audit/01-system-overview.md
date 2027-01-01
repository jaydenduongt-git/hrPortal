# 01 — System Overview (`hrPortal @ 59978ff`)

## Business Purpose
End-to-end HR timekeeping, shift scheduling, exception review, 4-eyes approval, and monthly payroll finalization portal for PMK Foods across 4 branches (`CN1`–`CN4`) and 2 operational teams (`BAN_HANG`, `KHO_HANG`).

## Key Documentation & Contracts
- `AGENTS.md` — strict scope, Vietnamese normalization, PG18 `hr` schema `camelCase` + `...Date`, CSP (`0` inline style), mandatory 3-model pre-commit gate (§7).
- `docs/UI_COMPONENT_STANDARD.md` — modal/popup/pin UI standards.
- `hr-attendance/docs/BRD_VA_HUONG_DAN_REVIEW_HR.md` — BRD calculation & review rules.
- `docs/QUY_TRINH_VAN_HANH_VA_KIEN_TRUC_HR_PORTAL.md` — operational workflow & architecture.
- `hr-attendance/docs/GCP_HR_PORTAL_ARCHITECTURE.md` — target Cloud Run + IAP deployment architecture.

## Components & Live Database State (PostgreSQL `18.6` @ `127.0.0.1:5436/pmk_hr_local`)
- **Backend:** FastAPI + Jinja2 + SQLAlchemy (`psycopg2`) in `app/` (`app/db.py`: 6,454 lines; `app/main.py`: 5,870 lines; `app/auth.py`: 389 lines).
- **Frontend:** Server-rendered Jinja2 (43 templates) + HTMX + vanilla CSS/JS (15 static assets).
- **Business Calc:** `payroll/engine.py` (300 lines), `payroll/recomputeAndVerify.py` (272 lines).
- **Ingest:** `ingest/mitaco/syncDaemon.py` (read-only from `MITACOSQL`), `hr-attendance/src/extractScheduleFromDriveExcel.py` (Google Drive `.xlsx`).
- **DB Objects (`hr` schema):** `42` tables, `56` views, `0` matviews, `72` functions (`56` `SECURITY DEFINER`, `0` personal owner, `0` `PUBLIC EXEC`), `26` triggers, `95` indexes.
- **dbt Models:** None (`0` `dbt_project.yml` files in this repository).
- **Key Row Counts:** `corePunch` = `7,172`, `corePunchAdjustment` = `5`, `coreShiftAssignment` = `5,870`, `coreSchedVersion` = `53` (`DRAFT: 41`, `PUBLISHED: 12`), `coreAttendanceReviewDecision` = `65`, `coreBrdRuleConfig` = `4`, `coreBrdEmployeeOverride` = `2`, `vwPrelimReview` = `2,321`, `vwDailyAttendance` = `20`, `corePayrollPeriod` = `1` (`2026-12-01` `OPEN`).

## End-to-End Data Flow
`MITACOSQL (read-only)` → `syncDaemon.py` → `hr.corePunch` → `hr.vwEffectivePunch` (+ `corePunchAdjustment`) → `hr.vwPrelimReview` (joined with `coreShiftAssignment`, `coreBrdEmployeeOverride`, `coreAttendanceReviewDecision`) → `hr.vwDailyAttendance` → `/tong-cong`, `/duyet-cong/da-duyet`, `/my`, `export.csv`, and `hr.fnClosePayrollPeriod`.

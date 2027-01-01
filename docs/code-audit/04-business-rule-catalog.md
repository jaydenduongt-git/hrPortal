# 04 — Business Rule Catalog (`hrPortal @ 59978ff`)

| Rule ID | Business Description | Requirement Source | Config / SSOT Location |
| --- | --- | --- | --- |
| `BR-00.1` | Flag days with total working time `> 16h` (`> 960` min) for review | `BRD_VA_HUONG_DAN_REVIEW_HR.md` | `app/main.py` (`passReason`) + `vwPrelimReview.sql` |
| `BR-00.2` | Deduplicate consecutive double-tap punches with gap `<= 900s` (15m) | `BRD_VA_HUONG_DAN_REVIEW_HR.md` | `coreBrdRuleConfig` (`DEDUP_GAP_SEC=900`) + `punch_dedup` CTE |
| `BR-01.1/01.2` | Contiguous 2-shift days (`endLocal = next.startLocal`) with 2 punches deduct `-60m` break | `BRD_VA_HUONG_DAN_REVIEW_HR.md` | `coreBrdRuleConfig` (`CONTIGUOUS_BREAK_MIN=60`) + `vwPrelimReview.sql` |
| `BR-02` | Split 4 punches chronologically across 2-shift days (shift 1: p1–p2, shift 2: p3–p4) | `BRD_VA_HUONG_DAN_REVIEW_HR.md` | `vwPrelimReview.sql` (`approved_schedule_base`) |
| `TX-10H` | Minimum 600m floor for TX drivers with `>= 4` raw punches | `BRD_VA_HUONG_DAN_REVIEW_HR.md` | `coreBrdRuleConfig` (`DRIVER_FLOOR_MIN=600`) |
| `AUTO_10H` | Fixed `600` total / `480` day / `0` night / `120` OT / `1.00` man-day for `PMK00018`, `PMK00062` when `punchCount >= 1` | `AGENTS.md` §4 & `payroll/engine.py:176-177` | `coreBrdEmployeeOverride` (date-effective in Migration `080`) |
| `SEC-4EYES` | Strict 4-eyes (`decidedBy <> proposedBy`) for `ADD`/`SUPPRESS`/`RETIME`; team-scoped `APPROVER_BAN_HANG` / `APPROVER_KHO_HANG` | `AGENTS.md` / Migrations `069`, `074`, `075` | `fnRecordAttendanceDecision`, `fnBulkApproveAttendanceDecisions`, `team_scope_group` |
| `PAY-LOCK` | `VERIFY` blocked on `LOCKED` periods; `LOCK` checksum hashes `totalWorkingMin`, `dayMin`, `nightMin`, `otMin`, `totalManDay` | Migrations `077`, `081` | `hr."fnClosePayrollPeriod"` |

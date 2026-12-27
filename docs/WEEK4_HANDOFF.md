# PMK Foods `hrPortal` — Week 4 Handoff

> **Updated:** `2026-12-27` · **Repo:** `jaydenduongt-git/hrPortal` · **Local PG:** `PostgreSQL 18.6` (`127.0.0.1:5436`, DB `pmk_hr_local`, single schema `hr`) · **GCP spend:** `$0`.

## 1. Completed in Week 4

| Commit | Capability | Key Proof |
|---|---|---|
| `13ad788` | SCD2 virtual punch ledger (`004_punch_adjustment_scd2_rbac.sql`), `SECURITY DEFINER` RPCs (`hr_portal_rw` `EXECUTE`-only), functional RBAC (`coreRolePermission`), BRD Founder escalation, CSRF, DevAuth default `503` | `9/9` live PG security & SCD2 gates |
| `d6fba13` | Canonical fail-closed `hr."vwPunchReviewQueue"` (`005_punch_review_queue.sql`) separating `ATTENTION` / `ESCALATION` / `GOOD` + server-side `GOOD`-row guard | `GOOD` without evidence blocked; with evidence escalated to `FOUNDER` |
| `e718c27` | Moved `LOW · CO_PUNCH_PAIR`-only rows (`score=20`) to `GOOD`, kept `FOUNDER` guard on `SUPPRESS`/`RETIME` | `CO_PUNCH_PAIR` `SUPPRESS` escalated with `FRAUD_SIGNAL_DAY` |
| `7e93707` | Added `BRD_AUTO_10H` rule for `PMK00018` (`26/26` `GOOD`) & `PMK00062` (`20/20` `GOOD`); single-source RPC tier lookup | `ATTENTION=143`, `GOOD=1,346`, `ESCALATION=0` |
| `bbcbb89` | Synced `MITACOSQL.dbo.CaLamViecNew` (`61/61` real shifts) into `coreShiftTemplate`, added shift `start/end` (`006_shift_template_times_view.sql`) & `⚠ Quẹt đúp` badge on `/punches/{emp}/{date}` | `PMK00184` `2026-12-22`: `03:00→07:30`, `11:00→17:00`, `Quẹt đúp 3p` |
| `a2719a6` | Option A **pure single-table SCD2** (`007_single_table_scd2_mita.sql`) using PG 18 `WITHOUT OVERLAPS` temporal constraints + `AS-OF` shift joins + `vw*Current` + `coreMitaSyncRun` | Zero `*Hist` tables, `ZERO FAN-OUT` proven |
| `3eb223f` | Closed all 5 SCD2 sync gaps (employee SCD2 close-and-insert, `vw*Current` parity, `syncRunId` + `OK`/`FAILED` manifest, `MISSING_IN_SOURCE`, close-only `UPDATE` immutability triggers) | `coreMitaSyncRun` **`7/7 OK`**, `PASS U1–U3` |
| *(this sprint)* | **`EMPLOYEE` self-only isolation** (fail-closed `403` when unlinked or cross-employee on `/workhours`, `/partials/workhours`, `/export/workhours`, `/punches/{emp}/{date}`), portable relative skill symlinks (`../../../../../shared/skills`), root tests added to `.github/workflows/ci.yml`, empty-PG restore drill | Restore drill exact match (`16` tables, `1,488` rows, `604,170` min, `3,846` MITA punches, `0` orphans) |

## 2. Live PG 18.6 Data Accuracy Snapshot (`2026-12-27`)
- `vwBranchSummary` = `vwEmployeeSummary (PAYROLL)` = `vwDailyAttendance (non-DEMO)` = `vwPunchReviewQueue (non-DEMO)` = **`1,488` rows · `10,069.50` hrs · `1,019.98` man-days**.
- `orphan_emp_refs=0`, `dup_current_emp=0`, `dup_current_pay=0`, `dup_current_shift=0`.
- `windowSource`: `MASTER 1,441 (96.8%)`, `FIXED_10H 40`, `INFERRED 8`, `UNKNOWN 0`.

## 3. Single Path of Truth for Skills (All 3 Models)
- Canonical SSoT: `/Users/thinhduong/dev/ai-projects/shared/skills/` (relative symlink `../../../../../shared/skills` inside `hrPortal/.claude/skills` and `hrPortal/.agents/skills`).
- Verified live reads of `2026-12-27` lessons by **Claude Code**, **Codex**, and **Gemini**.

## 4. Phase 1 Closure Status (`2026-12-27`)
- **Done & live in CI / repo:**
  - Migration `008_full_fraud_signals.sql`: 11/11 fraud signals (`partialCoverage = FALSE`).
  - Migration `009`: `allowEarly` / `allowLate` / `extraShiftFlag` synced into `corePayrollFinal` via SCD2 (`84644c3`).
  - `.github/workflows/ci.yml`: `pg18-integration` service job running migrations `001–008` + live RBAC/SCD2 tests with `REQUIRE_LIVE_PG=1` (zero skips).
  - `payroll/engine.py` + `payroll/recomputeAndVerify.py`: cluster-based gapped 2-shift calculation + `%TX%` `600m` floor on gapped 2-shift days (**`97.71%` match, `1,023 / 1,047` employee-days**, `16` diffs mostly Dec 21–22 `4 Punches` + `8` `PHAT_SINH_AUTO_*` missing templates); verifier now **fails closed (`exit 2`)** on empty/mismatch/missing-template.
  - Portal Phase 1 additions: `/dq` Daily DQ Scorecard (read-only `hr."vw*"`), `/export/phase1.xlsx` (5 sheets: `Summary`, `Detail`, `Tổng Công`, `Rule Trace`, `Discrepancy`, formula-safe), live derived rule-trace badges on `/rule-trace`, PWA `manifest.json`.
- **Remaining before formal Phase 1 close / Week 5 GCP spend (`$0` until Founder sign-off):**
  1. Resolve or document the remaining `16` Dec 21–22 `4 Punches` diffs & `8` `PHAT_SINH_AUTO_*` missing templates, and import Nov `LOCKED` (`1,800` rows) into local PG so Nov parity is non-empty.
  2. Verified Google Cloud `IapAuth` JWT (Week 5), automated daily digest (Week 5), optional `VI/EN` toggle, and Founder sign-off on Phase 1 close / Vietnam PDPL Art. 20.
  3. 12-week `btree_gist` scheduler generator & UI (Phase 3 / Weeks 8–11).

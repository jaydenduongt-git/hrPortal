# PMK HR Attendance (`hrPortal`) — Agent Contract

Applies to all 3 models (Gemini, Claude Code, Codex). Follow canonical skills in `.agents/skills/` / `.claude/skills/`.

## 1. Strict Scope (Non-Negotiable)
- Change **only** what the user explicitly requested. Do not add, remove, restyle, or refactor unrelated sections.
- Never touch unrelated dirty files (e.g., `hr-attendance/src/syncDailyReviewGsheet.py`).
- Never guess columns, credentials, live DB state, or UI behavior — inspect live state first.

## 2. Vietnamese & Excel Import Safety
- Normalize every `shiftCode` comparison via `normalize_shift_code()` (NFC, uppercase, Vietnamese `Đ/đ → D`) so Excel `CN1_DP_CĐ` matches PG `CN1_DP_CD`.
- Preserve Vietnamese diacritics in `aliasKey` (`A HÒA` ≠ `A HOA`) to prevent cross-employee mis-mapping.
- Guard every import style (`MERGE_EMPTY`, `UPSERT_DIFF`, `REPLACE_DRAFT`, `REPLACE_SCRATCH`) against duplicate `(versionId, normShiftCode, attendanceDate, employeeCode)`.

## 3. PostgreSQL 18.6 & SCD2 Rules
- Single schema `hr`, quoted `camelCase` prefixes (`core*`, `pii*`, `vw*`, `fn*`, zero `_`).
- Timestamp columns MUST end with `...Date` (never `...At`).
- `app/db.py` queries strictly `vw*` / `fn*` only — never raw tables.
- Test every new migration **2× idempotently** (`-v ON_ERROR_STOP=1`) and dry-run mutations as real role **`hr_portal_rw`** inside `BEGIN ... ROLLBACK`.
- Never use `%02d` in PG `format()` (use `lpad(..., 2, '0')`); never insert generated columns (`aliasKey`); check check constraints (`coreEmployee.changeType`) and SCD2 triggers (`fnGuardEmployeeScd2Update`, `fnGuardApprovedGroupAssignment`).
- **Same-day alias edits:** `fnUpdateEmployeeAlias` updates in-place when `lower("effectivePeriod") = v_start` (keeping `isActiveToday = true`) and copies `fullNameVi` on SCD2 rotation.
- **NEVER write to `MITACOSQL`.**

## 4. Business-Truth Rules
- **Unlocked days (`isLocked = false`):** never display daily total hours pill on `/lich` hover cards.
- **`IsFixed10hEmp` (`600m`):** applies ONLY to `PMK00018` and `PMK00062` (not other `TX` employees).
- Do not bypass locked-day DB triggers (`LOCKED`) without explicit Founder authorization.

## 5. UI / Popup / CSP Verification
- Follow [`docs/UI_COMPONENT_STANDARD.md`](docs/UI_COMPONENT_STANDARD.md).
- Strict CSP: **`0` inline `style=`**, `0` inline `<script>`, `0` `eval`.
- Always bump `?v=XX` on modified `.css` / `.js` assets in `app/templates/base.html`.
- For any interactive UI change (popup, hover, pin, drag, modal, filter), verify behavior in **headless Chrome** (hover/click/`dragstart`/bounding rect) before claiming completion.
- Remember: local `uvicorn --reload` resets ephemeral `_PROCESS_CSRF_SECRET` if `CSRF_SECRET` is not set in local env; pass a local `CSRF_SECRET` env var (never committed to Git) to avoid `403 CSRF` on open tabs.

## 6. Commit & Verification Hygiene
- Run `make check` / `unittest` (`test_portal_app.py`, `test_sync_daemon_window.py`) and ensure pre-push `make -C hr-attendance check` passes before pushing.
- One focused change per commit (`feat|fix|style(scope): ...`). Report only verified outputs and commit SHAs concisely in Vietnamese.

## 7. Mandatory `"3 models:"` Trigger Rule (Non-Negotiable)
- Whenever the Founder writes **`3 models:`** (or **`3 model:`**), the builder **MUST** invoke **BOTH** non-author reviewers in parallel in read-only mode on the actual diff/plan **writing to separate files** so neither output truncates or buries the other:
  1. `claude -p --permission-mode plan "<prompt>" > /tmp/claude_review.txt 2>&1`
  2. `codex exec -s read-only -o /tmp/codex_review.txt "<prompt>" > /dev/null 2>&1`
  3. Print both files cleanly and delete them after reporting.
- Fix every concrete bug, security gap, or boundary defect flagged by either reviewer (max 2 fix-and-re-review rounds, then escalate as `DEC-*`).
- **Zero fake consensus:** Always report each model's real verdict (`PASS` / `FAIL` / `UNAVAILABLE / TIMEOUT`) honestly — never claim "3 models agreed" if one model was skipped or did not return output.

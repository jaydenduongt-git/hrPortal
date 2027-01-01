# 06 — Model 1 Findings (Gemini — Business Logic & Correctness)

- **Model:** Gemini (Antigravity) · **Baseline:** `59978ff` (extends blind audit `1fd9421`)

## Verified & Fixed in This Session
1. **B-LOGIC-01 (P0, Fixed in `3bbec4b`):** `AUTO_10H` split corrected from `600/0` to `480/0/120/1.00` in both `approved_schedule_base` and `unscheduled_punches`, date-effective on `attendanceDate`.
2. **B-LOGIC-02 (P1, Fixed in `3bbec4b`):** `tong_cong.html` now renders truncation warning banner when `matrix.truncated == True`.
3. **B-LOGIC-03 (P0, Fixed in `3bbec4b`):** Removed accidental `ORDER BY` inside `count(*) OVER` on contiguous 2-shift `totalManDay` (caught during pre-commit review).

## Remaining / Open (Pending Cross-Review)
- **OPEN-01 (P2, Probable):** `payroll/engine.py:176-177` still maintains hardcoded `DEFAULT_FIXED_10H_EMPLOYEES` separately from `hr."coreBrdEmployeeOverride"`.
- **OPEN-02 (P2, Unverified):** `2` live `> 16h` days (`BR-00.1`) and `1` multi-shift odd-punch day noted in `1fd9421` still need fixture tests.
- **OPEN-03 (P2, Verified):** `2` pre-existing live-data failures in `tests/test_portal_app.py` (`emp_cnt = 18 < 55` and header assertion).

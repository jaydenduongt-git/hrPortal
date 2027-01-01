# 11 — Root Cause Analysis

1. **Unreviewed commits (`87136cc`, `b0c2bbd`):** `AGENTS.md` §7 previously required keyword `"3 models:"` and lacked `.githooks/pre-commit`. Fixed structurally in `756d4a1`.
2. **`AUTO_10H` drift (`b0c2bbd`):** SQL override ran only in `unscheduled_punches` using `now()` and put `120m` OT into `dayMin`. Fixed in `3bbec4b` (Migration `080`).
3. **`tab=attention` payload bloat:** Server rendered all `filter_options` inline in `<thead>` (`573 KB`) on every load. Fixed in `f6d3f64` (`-93.6% THEAD`).
4. **Redundant sorting in `punch_agg`:** 12 separate `array_agg(... ORDER BY ...)` calls sorted every employee-day repeatedly. Fixed in `59978ff` (`-36.4%` exec time).
5. **Partial `REPLACE_SCRATCH` deletes:** Separate autocommit transactions per call risked wiping schedules mid-import. Fixed in `69f8458`.

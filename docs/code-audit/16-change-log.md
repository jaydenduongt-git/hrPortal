# 16 — Change Log

| Commit | Batch | Summary |
| --- | --- | --- |
| `756d4a1` | Gate | Mandatory 3-model pre-commit review receipts & hooks (`pre-commit`, `pre-merge-commit`, `commit-msg`, `pre-push`, `18/18` tests) |
| `3bbec4b` | B redo | Migration `080`: `AUTO_10H` `600/480/0/120/1.00`, date-effective join, `LOCKED` period guard, `truncated` banner, Drive download isolation |
| `4b63aa3` | C1 | Migration `081`: decouple `SESSION_SECRET` from `CSRF_SECRET`, add `dayMin`/`nightMin`/`otMin` + sargable range to `LOCK` checksum |
| `69f8458` | C2 | Atomic `REPLACE_SCRATCH` / `REPLACE_DRAFT` import with savepoints + real-time session `isActive`/`roleCode` re-check |
| `5d5fbc3` | C3 | `team_scope_group` SSOT, scope `export.csv`, remove 8 unused imports |
| `f6d3f64` | C4 | Lazy-load header filter dropdowns (`-536 KB` / `-93.6% THEAD`) |
| `59978ff` | C5 | Migration `082`: single-pass `punch_grouped` CTE (`-36.4%` exec, exact checksum match) |

# Claude Code — PMK Foods `hrPortal` Operating Rules

This repository uses [`AGENTS.md`](AGENTS.md) as the local contract and **`/Users/thinhduong/dev/ai-projects/shared/skills/`** (symlinked at `.claude/skills/`) as the **single path of truth for skills across all 3 models** (Gemini, Claude Code, Codex).

1. **Read Required Skills First (Mandatory):** Before reviewing or editing, explicitly read the relevant `SKILL.md` (and `references/lessons.md` when relevant) under `.claude/skills/` (`/Users/thinhduong/dev/ai-projects/shared/skills/`):
   - Migrations / DDL / RBAC / triggers: `.claude/skills/safe-database-change/SKILL.md`
   - SQL queries / views / indexing: `.claude/skills/sql-engineering/SKILL.md`
   - Python / FastAPI / ingest scripts: `.claude/skills/python-engineering/SKILL.md`
   - Unit / integration / contract tests: `.claude/skills/contract-and-integration-testing/SKILL.md`
   - Pipeline health / reconciliation: `.claude/skills/data-pipeline-analysis/SKILL.md`
   - Security / PII / RBAC: `.claude/skills/data-security-and-privacy/SKILL.md`
   - Impact review: `.claude/skills/change-impact-review/SKILL.md`
   - Dimensional / SCD2 modeling: `.claude/skills/kimball-data-modeling/SKILL.md`
   - Excel reports: `.claude/skills/excel-reporting/SKILL.md`
2. **State Skills Read:** End your final response with `Skills read: <skill1>, <skill2>, ...`.
3. **Never Guess Live State or Mutate Prod:** Never invent columns, credentials, or live DB results. All timestamp columns MUST end with `...Date` (never `...At`), single schema `hr`, quoted `camelCase` prefixes (`core*`, `pii*`, `vw*`, zero `_`).
4. **Read-Only Reviews:** In `--permission-mode plan`, never modify files. Use `hr-attendance/.venv/bin/python` for checks.

"""Fail-closed pre-push quality & safety gate for hrPortal app/, db/migrations/, ingest/, and tests/.

Exit codes:
  0 — all checks passed
  2 — check failed or required tool/target missing (never silently skipped)
"""

from __future__ import annotations

import py_compile
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUFF_CANDIDATES = [
    ROOT / "../data-platform/ingestion/pmk_dw_preprod/.venv/bin/ruff",
    ROOT / "hr-attendance/.venv/bin/ruff",
]
PY_CANDIDATE = ROOT / "hr-attendance/.venv/bin/python"

# Full-file CSP checks (no data-style= false positives; catches multiline style\n= and <style> tags)
INLINE_STYLE_ATTR_RE = re.compile(r"(?<![a-zA-Z0-9_-])style\s*=", re.IGNORECASE | re.DOTALL)
STYLE_TAG_RE = re.compile(r"<\s*style\b", re.IGNORECASE)
SQL_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
SQL_LINE_COMMENT_RE = re.compile(r"--[^\n]*")
DROP_VIEW_NAME_RE = re.compile(
    r'\bDROP\s+VIEW\s+(?:IF\s+EXISTS\s+)?(?:(?:"?hr"?)\.)?"?([A-Za-z_][A-Za-z0-9_]*)"?',
    re.IGNORECASE,
)
GRANT_SELECT_VIEW_RE = re.compile(
    r'\bGRANT\s+SELECT\s+ON\s+(?:(?:"?hr"?)\.)?"?([A-Za-z_][A-Za-z0-9_]*)"?\s+TO\b',
    re.IGNORECASE,
)
MIGRATION_NUM_RE = re.compile(r"^(\d+)_")


def _find_ruff() -> str:
    for cand in RUFF_CANDIDATES:
        resolved = cand.resolve()
        if resolved.is_file():
            return str(resolved)
    print("[portal-gate] FAIL: pinned ruff binary not found in repo venvs", file=sys.stderr)
    raise SystemExit(2)


def _strip_sql_comments(sql: str) -> str:
    no_block = SQL_BLOCK_COMMENT_RE.sub("", sql)
    return SQL_LINE_COMMENT_RE.sub("", no_block)


def _list_python_files() -> list[Path]:
    files = sorted((ROOT / "app").rglob("*.py")) + sorted((ROOT / "ingest").rglob("*.py"))
    return [f for f in files if "__pycache__" not in f.parts and ".venv" not in f.parts]


def check_ruff_f821_e9() -> None:
    ruff_bin = _find_ruff()
    py_files = _list_python_files()
    if not py_files:
        print("[portal-gate] FAIL: zero Python files found under app/ and ingest/", file=sys.stderr)
        raise SystemExit(2)
    rel_targets = [str(p.relative_to(ROOT)) for p in py_files]
    cmd = [ruff_bin, "check", "--no-respect-gitignore", "--select", "F821,E9", *rel_targets]
    res = subprocess.run(cmd, cwd=ROOT, check=False)
    if res.returncode != 0:
        print("[portal-gate] FAIL: ruff F821/E9 found undefined names or syntax errors", file=sys.stderr)
        raise SystemExit(2)
    print(f"[portal-gate] OK: ruff F821,E9 clean ({len(rel_targets)} files)")


def check_py_compile() -> None:
    py_files = _list_python_files()
    if not py_files:
        print("[portal-gate] FAIL: zero Python files found under app/ and ingest/", file=sys.stderr)
        raise SystemExit(2)
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except py_compile.PyCompileError as exc:
            print(f"[portal-gate] FAIL: py_compile {pf.relative_to(ROOT)}: {exc}", file=sys.stderr)
            raise SystemExit(2) from exc
    print(f"[portal-gate] OK: py_compile clean ({len(py_files)} files)")


def check_zero_inline_styles() -> None:
    templates = sorted((ROOT / "app/templates").rglob("*.html"))
    if not templates:
        print("[portal-gate] FAIL: zero templates found under app/templates/", file=sys.stderr)
        raise SystemExit(2)
    violations: list[str] = []
    for tpl in templates:
        text = tpl.read_text(encoding="utf-8")
        if INLINE_STYLE_ATTR_RE.search(text):
            violations.append(f"{tpl.relative_to(ROOT)}:inline-style")
        if STYLE_TAG_RE.search(text):
            violations.append(f"{tpl.relative_to(ROOT)}:style-tag")
    if violations:
        print(
            f"[portal-gate] FAIL: CSP violation in template(s): {', '.join(violations[:10])}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    print(f"[portal-gate] OK: 0 inline style= or <style> ({len(templates)} templates)")


def check_migration_view_grants() -> None:
    mig_dir = ROOT / "db/migrations"
    sql_files = sorted(mig_dir.glob("*.sql"))
    if not sql_files:
        print("[portal-gate] FAIL: zero migrations found under db/migrations/", file=sys.stderr)
        raise SystemExit(2)
    checked = 0
    violations: list[str] = []
    for sf in sql_files:
        m = MIGRATION_NUM_RE.match(sf.name)
        if not m:
            violations.append(f"{sf.name}:invalid-filename")
            continue
        if int(m.group(1)) < 59:
            continue
        checked += 1
        clean_sql = _strip_sql_comments(sf.read_text(encoding="utf-8"))
        dropped_views = {v.lower() for v in DROP_VIEW_NAME_RE.findall(clean_sql)}
        granted_views = {v.lower() for v in GRANT_SELECT_VIEW_RE.findall(clean_sql)}
        missing = sorted(dropped_views - granted_views)
        if missing:
            violations.append(f"{sf.name}:missing-grant-for={','.join(missing)}")
    if checked == 0:
        print("[portal-gate] FAIL: zero migrations >= 059 checked", file=sys.stderr)
        raise SystemExit(2)
    if violations:
        print(
            f"[portal-gate] FAIL: migration view-grant violation(s): {', '.join(violations)}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    print(f"[portal-gate] OK: migration view grants verified ({checked} migrations >= 059)")


def check_unit_tests() -> None:
    if not PY_CANDIDATE.is_file():
        print(f"[portal-gate] FAIL: missing venv python {PY_CANDIDATE}", file=sys.stderr)
        raise SystemExit(2)
    test_modules = [
        "tests/test_sync_daemon.py",
        "tests/test_sync_daemon_window.py",
        "tests/test_sync_employee_payroll.py",
    ]
    missing = [t for t in test_modules if not (ROOT / t).is_file()]
    if missing:
        print(f"[portal-gate] FAIL: missing unit test(s): {missing}", file=sys.stderr)
        raise SystemExit(2)
    cmd = [str(PY_CANDIDATE), "-m", "unittest", *test_modules]
    res = subprocess.run(cmd, cwd=ROOT, check=False)
    if res.returncode != 0:
        print("[portal-gate] FAIL: root unit tests failed", file=sys.stderr)
        raise SystemExit(2)
    print(f"[portal-gate] OK: root unit tests clean ({len(test_modules)} suites)")


def check_fastapi_smoke() -> None:
    if not PY_CANDIDATE.is_file():
        print(f"[portal-gate] FAIL: missing venv python {PY_CANDIDATE}", file=sys.stderr)
        raise SystemExit(2)
    smoke_code = r"""
import sys
from fastapi.testclient import TestClient
from app.main import create_app

routes = [
    "/",
    "/lich?group=KHO_HANG",
    "/duyet-cong/so-bo",
    "/duyet-cong/so-bo/export.csv",
    "/partials/duyet-cong/edit-modal?emp=PMK00050&date=2026-12-28&shift=CN2_XLDH_Ca2",
    "/duyet-cong/da-duyet",
    "/tong-cong",
    "/summary",
    "/detail-by-employee",
    "/fraud",
    "/my",
    "/my?emp=PMK00010",
    "/admin/bao-mat",
]
with TestClient(create_app(), raise_server_exceptions=True) as client:
    for path in routes:
        resp = client.get(path, follow_redirects=False)
        if resp.status_code != 200:
            print(f"SMOKE FAIL: GET {path} -> HTTP {resp.status_code}", file=sys.stderr)
            sys.exit(2)
    r_risk = client.get("/risk", follow_redirects=False)
    if r_risk.status_code != 302 or "/duyet-cong/so-bo?tab=attention" not in r_risk.headers.get("location", ""):
        print(f"SMOKE FAIL: GET /risk expected 302 -> /duyet-cong/so-bo?tab=attention, got {r_risk.status_code} {r_risk.headers.get('location')}", file=sys.stderr)
        sys.exit(2)
print(f"[portal-gate] OK: FastAPI GET smoke clean (lifespan + no-redirect, {len(routes)} routes + retired /risk redirect)")
"""
    res = subprocess.run([str(PY_CANDIDATE), "-c", smoke_code], cwd=ROOT, check=False)
    if res.returncode != 0:
        print("[portal-gate] FAIL: FastAPI route smoke test failed", file=sys.stderr)
        raise SystemExit(2)


HARDCODED_BRD_EMP_RE = re.compile(r"\b(PMK00018|PMK00062)\b")


def check_no_hardcoded_brd_codes() -> None:
    """Block hardcoded AUTO_10H employee codes across ALL Python files & Jinja templates (SSOT is DB)."""
    targets = _list_python_files() + sorted((ROOT / "app/templates").rglob("*.html"))
    violations: list[str] = []
    for path in targets:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if HARDCODED_BRD_EMP_RE.search(text):
            violations.append(str(path.relative_to(ROOT)))
    if violations:
        print(
            f"[portal-gate] FAIL: hardcoded BRD AUTO_10H employee code(s) found in: {', '.join(violations)}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    print(f"[portal-gate] OK: 0 hardcoded AUTO_10H employee codes ({len(targets)} files)")


def check_secdef_hygiene() -> None:
    """Verify 0 SECURITY DEFINER functions in hr have personal owner or PUBLIC EXECUTE."""
    if not PY_CANDIDATE.is_file():
        print(f"[portal-gate] FAIL: missing venv python {PY_CANDIDATE}", file=sys.stderr)
        raise SystemExit(2)
    sql_check = r"""
import sys
from sqlalchemy import text
from app.db import get_engine

eng = get_engine()
with eng.connect() as conn:
    bad_owner = conn.execute(text('''
        SELECT p.proname, pg_get_userbyid(p.proowner)
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'hr' AND p.prosecdef
          AND pg_get_userbyid(p.proowner) <> 'hr_adjust_owner'
        ORDER BY p.proname
    ''')).fetchall()
    bad_pub = conn.execute(text('''
        SELECT p.proname
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'hr' AND p.prosecdef
          AND has_function_privilege('public', p.oid, 'EXECUTE')
        ORDER BY p.proname
    ''')).fetchall()
    total = conn.execute(text('''
        SELECT count(*)
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'hr' AND p.prosecdef
    ''')).scalar_one()
if bad_owner or bad_pub or total == 0:
    print(f"SECDEF FAIL: total={total} bad_owner={bad_owner} bad_pub={bad_pub}", file=sys.stderr)
    sys.exit(2)
print(f"[portal-gate] OK: SECURITY DEFINER hygiene clean ({total} fns, 0 personal owner, 0 PUBLIC EXEC)")
"""
    res = subprocess.run([str(PY_CANDIDATE), "-c", sql_check], cwd=ROOT, check=False)
    if res.returncode != 0:
        print("[portal-gate] FAIL: SECURITY DEFINER hygiene check failed", file=sys.stderr)
        raise SystemExit(2)


def main() -> int:
    check_ruff_f821_e9()
    check_py_compile()
    check_zero_inline_styles()
    check_no_hardcoded_brd_codes()
    check_migration_view_grants()
    check_secdef_hygiene()
    check_unit_tests()
    check_fastapi_smoke()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

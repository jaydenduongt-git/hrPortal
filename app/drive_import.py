"""Google Drive Excel schedule import bridge for hrPortal /lich.

Uses the verified single-folder extractor (hr-attendance/src/extractScheduleFromDriveExcel.py)
via a clean JSON subprocess so portal imports stay strictly isolated and fail-closed.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
import unicodedata

DEFAULT_DRIVE_FOLDER_ID = "12aCH0qmp8NdWBIW-1n1vwaljFbec_P10"

_REPO_ROOT = Path(__file__).resolve().parent.parent
_HR_ATTENDANCE_DIR = _REPO_ROOT / "hr-attendance"
_CACHE_DIR = _HR_ATTENDANCE_DIR / "logs" / "drive_excel_cache"

_BRANCH_LABEL_TO_CODE = {
    "BVB": "CN1",
    "CN1": "CN1",
    "CN1 · BVB": "CN1",
    "TC4": "CN2",
    "CN TC4": "CN2",
    "CN2": "CN2",
    "CN2 · TC4": "CN2",
    "TU": "CN3",
    "CN TÂN UYÊN": "CN3",
    "CN3": "CN3",
    "CN3 · TU": "CN3",
    "DĨ AN": "CN4",
    "CN DĨ AN": "CN4",
    "CN4": "CN4",
    "CN4 · DĨ AN": "CN4",
}


def normalize_lookup_key(raw: str) -> str:
    """Normalize Vietnamese text to NFC uppercase key preserving diacritics."""
    text = unicodedata.normalize("NFC", str(raw or ""))
    return re.sub(r"[ \t]+", " ", text).strip().upper()


def normalize_shift_code(raw: str) -> str:
    """Canonical shift code key matching PG templates (Vietnamese Đ/đ -> ASCII D)."""
    text = unicodedata.normalize("NFC", str(raw or "")).strip().upper()
    text = text.replace("Đ", "D")
    return re.sub(r"[ \t]+", " ", text)


def map_branch_label(label: str) -> str | None:
    key = normalize_lookup_key(label)
    if key in _BRANCH_LABEL_TO_CODE:
        return _BRANCH_LABEL_TO_CODE[key]
    # Prefer longest token-bounded match so 'CN10' never matches 'CN1'.
    for k, v in sorted(_BRANCH_LABEL_TO_CODE.items(), key=lambda kv: len(kv[0]), reverse=True):
        if re.search(rf"(?<![A-Z0-9]){re.escape(k)}(?![A-Z0-9])", key):
            return v
    return None


def _python_bin() -> str:
    venv_py = _HR_ATTENDANCE_DIR / ".venv" / "bin" / "python"
    return str(venv_py) if venv_py.is_file() else "python3"


def _resolve_key_file() -> str:
    env_key = os.environ.get("GOOGLE_KEY_FILE", "").strip()
    if env_key:
        return env_key
    env_file = _HR_ATTENDANCE_DIR / "msSQL.env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("GOOGLE_KEY_FILE="):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return ""


def _run_py_json(script: str, payload: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(_HR_ATTENDANCE_DIR)
    proc = subprocess.run(
        [_python_bin(), "-c", script],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=str(_HR_ATTENDANCE_DIR),
        env=env,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Drive helper failed").strip()
        raise RuntimeError(err.splitlines()[-1][:300])
    out = proc.stdout.strip()
    if not out:
        raise RuntimeError("Drive helper returned empty output.")
    return json.loads(out)


def list_drive_excel_files(folder_id: str = DEFAULT_DRIVE_FOLDER_ID) -> list[dict[str, Any]]:
    """List direct .xlsx/.xlsm/GSheet children in the configured Drive folder, newest first."""
    key_file = _resolve_key_file()
    if not key_file:
        raise RuntimeError("Thiếu cấu hình GOOGLE_KEY_FILE để kết nối Google Drive.")
    script = """
import json, sys
from pathlib import Path
from src.extractScheduleFromDriveExcel import list_direct_excel_files
req = json.loads(sys.stdin.read())
files, _tok = list_direct_excel_files(req["folder_id"], Path(req["key_file"]).expanduser())
files.sort(key=lambda x: str(x.get("modifiedTime") or ""), reverse=True)
print(json.dumps({"files": files}, ensure_ascii=False))
"""
    res = _run_py_json(script, {"folder_id": folder_id, "key_file": key_file}, timeout=30)
    return list(res.get("files") or [])


def extract_drive_excel_rows(
    *,
    folder_id: str = DEFAULT_DRIVE_FOLDER_ID,
    file_id: str,
    target_week: int | None = None,
    target_year: int | None = None,
    selected_tabs: list[str] | None = None,
) -> dict[str, Any]:
    """Download a single Drive Excel file and parse matching rows across both layouts."""
    key_file = _resolve_key_file()
    if not key_file:
        raise RuntimeError("Thiếu cấu hình GOOGLE_KEY_FILE để kết nối Google Drive.")
    # Extract week hint from filename when caller doesn't pass an explicit target_week
    script = """
import json, re, sys
from pathlib import Path
import openpyxl
from src.extractScheduleFromDriveExcel import (
    list_direct_excel_files,
    download_drive_excel,
    parse_workbook,
)
req = json.loads(sys.stdin.read())
files, token = list_direct_excel_files(req["folder_id"], Path(req["key_file"]).expanduser())
meta_file = next((f for f in files if f.get("id") == req["file_id"]), None)
if not meta_file:
    raise SystemExit("File not found in configured Drive folder.")
dest = download_drive_excel(meta_file, token, Path(req["cache_dir"]))
wb = openpyxl.load_workbook(dest, read_only=True, data_only=True)
sheet_names = list(wb.sheetnames)
wb.close()
src_name = str(meta_file.get("name", dest.name))
tw = req.get("target_week")
explicit_week = bool(tw)
if not tw:
    m_wk = re.search(r"tuan[_\\s-]*(\\d{1,2})\\b", src_name, re.I)
    if m_wk and "47-53" not in src_name and "-" not in m_wk.group(0):
        tw = int(m_wk.group(1))
rows, meta = parse_workbook(
    dest,
    target_week=tw,
    target_year=req.get("target_year"),
    source_file=src_name,
)
if not rows and tw is not None and not explicit_week:
    rows, meta = parse_workbook(
        dest,
        target_week=None,
        target_year=req.get("target_year"),
        source_file=src_name,
    )
sel_tabs = req.get("selected_tabs") or []
if sel_tabs:
    sel_set = set(sel_tabs)
    rows = [r for r in rows if r.tab_name in sel_set]
out_rows = [
    {
        "sourceFile": r.source_file,
        "tabName": r.tab_name,
        "branchRaw": r.branch,
        "week": r.week,
        "workDate": r.work_date,
        "shiftCode": r.shift_code,
        "employeeRaw": r.employee_raw,
        "employeeKey": r.employee_key,
    }
    for r in rows
]
print(json.dumps({
    "file": meta_file,
    "sheetNames": sheet_names,
    "meta": meta,
    "rows": out_rows,
    "detectedWeek": tw,
}, ensure_ascii=False))
"""
    return _run_py_json(
        script,
        {
            "folder_id": folder_id,
            "key_file": key_file,
            "file_id": file_id,
            "target_week": target_week,
            "target_year": target_year,
            "selected_tabs": selected_tabs or [],
            "cache_dir": str(_CACHE_DIR),
        },
        timeout=90,
    )


_NON_EMPLOYEE_TOKENS = frozenset({
    "KIỂM KÊ",
    "KIEM KE",
    "NGHỈ",
    "NGHI",
    "OFF",
    "PHÉP",
    "PHEP",
    "LỄ",
    "LE",
    "TẾT",
    "TET",
    "TRỐNG",
    "TRONG",
    "CHƯA CÓ",
    "CHUA CO",
    "ĐANG TUYỂN",
    "DANG TUYEN",
    "TĂNG CƯỜNG",
    "TANG CUONG",
    "BẢO TRÌ",
    "BAO TRI",
})

_HONORIFIC_RE = re.compile(r"^(?:A\.?|ANH|C\.?|CH\.?|CHỊ|CHI|CHÚ|CHU|CÔ|CO|EM)\s+", re.I)


def strip_honorific(key: str) -> str:
    return _HONORIFIC_RE.sub("", normalize_lookup_key(key)).strip()


def is_non_employee_token(raw_name: str) -> bool:
    k = normalize_lookup_key(raw_name)
    return not k or k in _NON_EMPLOYEE_TOKENS


def match_rows_against_aliases(
    raw_rows: list[dict[str, Any]],
    aliases: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split extracted Excel rows into (matched, unresolved) using smart vwEmployeeAliases lookup."""
    key_to_emp: dict[str, dict[str, Any]] = {}
    seen_key_owner: dict[str, str] = {}
    ambiguous_keys: set[str] = set()
    by_core_branch: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}

    key_to_emp_by_branch: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for al in aliases:
        k = normalize_lookup_key(str(al.get("aliasKey") or al.get("aliasRaw") or ""))
        if not k:
            continue
        code = str(al.get("employeeCode") or "").upper()
        if not code:
            continue
        alias_branch = str(al.get("branchCode") or "").upper()
        emp_branch = str(al.get("employeeBranchCode") or al.get("branchCode") or "").upper()
        emp_obj = {
            "employeeCode": code,
            "displayName": str(al.get("displayName") or ""),
            "aliasRaw": str(al.get("aliasRaw") or ""),
            "branchCode": emp_branch,
        }
        prev_owner = seen_key_owner.get(k)
        if prev_owner is not None and prev_owner != code:
            ambiguous_keys.add(k)
        else:
            seen_key_owner[k] = code
        if alias_branch:
            key_to_emp_by_branch.setdefault((alias_branch, k), {})[code] = emp_obj
        elif k not in ambiguous_keys:
            key_to_emp[k] = emp_obj
        core = strip_honorific(k)
        if core and len(core) >= 2:
            scope_br = alias_branch or emp_branch
            if scope_br:
                by_core_branch.setdefault((scope_br, core), {})[code] = emp_obj

    matched: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    seen_m: set[tuple[str, str, str, str]] = set()
    seen_u: set[tuple[str, str, str, str]] = set()

    for r in raw_rows:
        bc = map_branch_label(str(r.get("branchRaw") or ""))
        sc = normalize_shift_code(str(r.get("shiftCode") or ""))
        wdate_str = str(r.get("workDate") or "").strip()
        raw_name = str(r.get("employeeRaw") or "").strip()
        if not bc or not sc or not wdate_str or not raw_name:
            continue
        if is_non_employee_token(raw_name):
            continue
        try:
            datetime.date.fromisoformat(wdate_str)
        except ValueError:
            continue
        ekey = normalize_lookup_key(str(r.get("employeeKey") or raw_name))
        emp: dict[str, Any] | None = None
        # 1. Exact alias scoped to the row's branch takes highest precedence.
        branch_exact = key_to_emp_by_branch.get((bc, ekey), {})
        if len(branch_exact) == 1:
            emp = next(iter(branch_exact.values()))
        elif len(branch_exact) > 1:
            emp = None
        elif ekey not in ambiguous_keys and ekey in key_to_emp:
            cand = key_to_emp[ekey]
            cand_br = str(cand.get("branchCode") or "").upper()
            if not cand_br or cand_br == bc:
                emp = cand
        elif ekey not in ambiguous_keys:
            # Smart fallback only for non-ambiguous keys: honorific-stripped unique match
            # strictly scoped to the row's branch (never fall back across branches).
            core = strip_honorific(ekey)
            if core and len(core) >= 2:
                br_hits = by_core_branch.get((bc, core), {})
                if len(br_hits) == 1:
                    emp = next(iter(br_hits.values()))

        if emp is None:
            sig_u = (bc, sc, wdate_str, ekey)
            if sig_u not in seen_u:
                seen_u.add(sig_u)
                unresolved.append({
                    "branchCode": bc,
                    "shiftCode": sc,
                    "attendanceDate": wdate_str,
                    "sourceFile": str(r.get("sourceFile") or ""),
                    "sourceTab": str(r.get("tabName") or ""),
                    "rawName": raw_name,
                    "lookupKey": ekey,
                    "reason": "AMBIGUOUS" if ekey in ambiguous_keys else "NOT_FOUND",
                })
            continue
        sig_m = (bc, sc, wdate_str, emp["employeeCode"])
        if sig_m in seen_m:
            continue
        seen_m.add(sig_m)
        matched.append({
            "branchCode": bc,
            "shiftCode": sc,
            "attendanceDate": wdate_str,
            "sourceFile": str(r.get("sourceFile") or ""),
            "sourceTab": str(r.get("tabName") or ""),
            "rawName": raw_name,
            "employeeCode": emp["employeeCode"],
            "displayName": emp["displayName"],
            "homeBranchCode": emp["branchCode"],
        })
    return matched, unresolved

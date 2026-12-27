"""Fail-closed Week 53 (2026-12-28..2027-01-03) Excel -> PostgreSQL 18 loader.

Guarantees:
  * ZERO PII committed to Git (takes local --alias-xlsx and --week-xlsx paths).
  * Reuses hr."fnResolveEmployee" (from Migration 014) — ZERO fuzzy auto-merge!
  * Quarantines every UNKNOWN / AMBIGUOUS alias directly into hr."coreAliasReviewQueue".
  * Never touches PUBLISHED/LOCKED schedule versions (rebuilds only DRAFT 2026-12-28).
  * Reports only aggregate counts (zero employee names printed).
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import openpyxl
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "hr-attendance"))

from src.extractScheduleFromDriveExcel import parse_branch_tab  # noqa: E402

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
TAB_TO_BRANCH: dict[str, str] = {
    "BVB": "CN1",
    "TC4": "CN2",
    "TU": "CN3",
    "DĨ AN": "CN4",
}


def _norm_shift(code: str) -> str:
    return code.strip().upper().replace("Đ", "D")


def seed_aliases_from_sheet(conn, alias_xlsx: Path) -> dict[str, int]:
    wb = openpyxl.load_workbook(alias_xlsx, data_only=True, read_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = list(ws.iter_rows(values_only=True, min_row=2))
    wb.close()

    pairs: list[tuple[str, str]] = []
    for r in rows:
        if not r or len(r) < 4:
            continue
        emp_code = str(r[1] or "").strip().upper()
        nick = str(r[3] or "").strip()
        if emp_code and nick:
            pairs.append((emp_code, nick))

    # Detect duplicate nicknames across DIFFERENT employeeCodes -> quarantine!
    by_nick: dict[str, set[str]] = {}
    for emp_code, nick in pairs:
        nk = conn.execute(text('SELECT hr."fnAliasKey"(:n)'), {"n": nick}).scalar_one()
        by_nick.setdefault(nk, set()).add(emp_code)

    emp_map = {
        str(r["employeeCode"]).upper(): int(r["employeeId"])
        for r in conn.execute(text('SELECT "employeeId", "employeeCode" FROM hr."vwEmployeeCurrent"')).mappings().all()
    }

    inserted = 0
    quarantined = 0
    skipped = 0
    seen: set[tuple[int, str]] = set()

    for emp_code, nick in pairs:
        nk = conn.execute(text('SELECT hr."fnAliasKey"(:n)'), {"n": nick}).scalar_one()
        if len(by_nick.get(nk, set())) > 1:
            exists_q = conn.execute(
                text(
                    'SELECT 1 FROM hr."coreAliasReviewQueue" '
                    'WHERE "aliasKey" = :k AND "reasonCode" = \'AMBIGUOUS\' AND "statusCode" = \'OPEN\' LIMIT 1'
                ),
                {"k": nk},
            ).fetchone()
            if not exists_q:
                conn.execute(
                    text(
                        """
                        INSERT INTO hr."coreAliasReviewQueue" ("sourceRef", "aliasRaw", "reasonCode", "statusCode")
                        VALUES ('Master-NV-VH', :raw, 'AMBIGUOUS', 'OPEN')
                        """
                    ),
                    {"raw": nick},
                )
                quarantined += 1
            continue

        emp_id = emp_map.get(emp_code)
        if emp_id is None:
            skipped += 1
            continue
        if (emp_id, nk) in seen:
            continue
        seen.add((emp_id, nk))

        exists_a = conn.execute(
            text(
                'SELECT 1 FROM hr."coreEmployeeAlias" '
                'WHERE "aliasKey" = :k AND "branchScopeKey" = 0 '
                'AND "effectivePeriod" && daterange(DATE \'2026-01-01\', NULL, \'[)\') LIMIT 1'
            ),
            {"k": nk},
        ).fetchone()
        if exists_a:
            skipped += 1
            continue
        conn.execute(
            text(
                """
                INSERT INTO hr."coreEmployeeAlias" (
                    "employeeId", "branchId", "aliasRaw", "effectivePeriod",
                    "aliasSource", "confirmedBy", "confirmedDate"
                ) VALUES (
                    :eid, NULL, :raw, daterange(DATE '2026-01-01', NULL, '[)'),
                    'SHEET_SEED', 'loadWeek53@pmk', clock_timestamp()
                )
                """
            ),
            {"eid": emp_id, "raw": nick},
        )
        inserted += 1

    return {"sheetPairs": len(pairs), "inserted": inserted, "quarantinedAmbiguous": quarantined, "skipped": skipped}


def load_week53(pg_url: str, alias_xlsx: Path, week_xlsx: Path) -> dict[str, Any]:
    eng = create_engine(pg_url, future=True)
    with eng.begin() as conn:
        alias_stats = seed_aliases_from_sheet(conn, alias_xlsx)

        branch_ids = {
            str(r["branchCode"]).upper(): int(r["branchId"])
            for r in conn.execute(text('SELECT "branchId", "branchCode" FROM hr."coreBranch"')).mappings().all()
        }
        templates = {
            _norm_shift(str(r["shiftCode"])): (int(r["templateId"]), r["startLocal"], int(r["durationMin"]))
            for r in conn.execute(
                text(
                    'SELECT "templateId", "shiftCode", "startLocal", "durationMin" '
                    'FROM hr."coreShiftTemplate" WHERE "effectiveStatus" = \'ACTIVE\''
                )
            ).mappings().all()
        }

        wb = openpyxl.load_workbook(week_xlsx, data_only=True)
        inserted_assign = 0
        unresolved_cells = 0
        missing_templates: Counter[str] = Counter()
        overlap_conflicts = 0
        total_parsed = 0
        versions: dict[str, int] = {}

        for sn in wb.sheetnames:
            clean_sn = sn.strip().upper()
            if "NGUYÊN" in clean_sn or clean_sn not in TAB_TO_BRANCH:
                continue
            b_code = TAB_TO_BRANCH[clean_sn]
            b_id = branch_ids[b_code]

            res = parse_branch_tab(wb[sn], source_file=week_xlsx.name, target_week=53, target_year=2026)
            if not res:
                continue
            rows, _meta = res
            total_parsed += len(rows)

            # Reuse or create DRAFT version for (branchId, 2026-12-28)
            existing_v = conn.execute(
                text(
                    'SELECT "versionId", "status" FROM hr."coreSchedVersion" '
                    'WHERE "branchId" = :bid AND "periodStart" = DATE \'2026-12-28\' '
                    'ORDER BY "versionId" DESC LIMIT 1'
                ),
                {"bid": b_id},
            ).mappings().first()
            if existing_v and existing_v["status"] in ("PUBLISHED", "LOCKED"):
                continue
            if existing_v:
                vid = int(existing_v["versionId"])
                audit_cnt = int(
                    conn.execute(
                        text('SELECT COUNT(*) FROM hr."coreShiftAssignmentAudit" WHERE "versionId" = :vid'),
                        {"vid": vid},
                    ).scalar_one()
                )
                if audit_cnt > 0:
                    raise SystemExit(
                        f"Refusing to overwrite DRAFT versionId={vid} ({b_code}): "
                        f"found {audit_cnt} manual audit edit(s) in hr.\"coreShiftAssignmentAudit\"."
                    )
                # Safety guard: delete ONLY KHO_HANG assignments so re-running never wipes BAN_HANG.
                conn.execute(
                    text(
                        """
                        DELETE FROM hr."coreShiftAssignment" a
                        WHERE a."versionId" = :vid
                          AND NOT EXISTS (
                              SELECT 1
                              FROM hr."coreShiftTemplate" t
                              LEFT JOIN hr."coreBranchShift" bs
                                ON bs."branchId" = COALESCE(a."workBranchId", :bid)
                               AND bs."shiftKey" = hr."fnShiftKey"(t."shiftCode"::text)
                               AND upper_inf(bs."validPeriod")
                              WHERE t."templateId" = a."templateId"
                                AND COALESCE(
                                    bs."scheduleGroup",
                                    CASE WHEN hr."fnShiftKey"(t."shiftCode"::text) ~ '_(XLDH|TN)_' THEN 'BAN_HANG' ELSE 'KHO_HANG' END
                                ) = 'BAN_HANG'
                          )
                        """
                    ),
                    {"vid": vid, "bid": b_id},
                )
            else:
                vid = int(
                    conn.execute(
                        text(
                            """
                            INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status")
                            VALUES (:bid, DATE '2026-12-28', 7, 'DRAFT')
                            RETURNING "versionId"
                            """
                        ),
                        {"bid": b_id},
                    ).scalar_one()
                )
            versions[b_code] = vid

            for r in rows:
                wdate = datetime.date.fromisoformat(r.work_date)
                emp_res = conn.execute(
                    text('SELECT "employeeId", "matchStatus" FROM hr."fnResolveEmployee"(:raw, :bid, :wd, NULL)'),
                    {"raw": r.employee_raw, "bid": b_id, "wd": wdate},
                ).mappings().one()
                if emp_res["matchStatus"] != "MATCHED" or emp_res["employeeId"] is None:
                    unresolved_cells += 1
                    rk = conn.execute(text('SELECT hr."fnAliasKey"(:n)'), {"n": r.employee_raw}).scalar_one()
                    reason = "AMBIGUOUS" if emp_res["matchStatus"] == "AMBIGUOUS" else "UNKNOWN"
                    exists_q = conn.execute(
                        text(
                            'SELECT 1 FROM hr."coreAliasReviewQueue" '
                            'WHERE "aliasKey" = :k AND "statusCode" = \'OPEN\' LIMIT 1'
                        ),
                        {"k": rk},
                    ).fetchone()
                    if not exists_q:
                        conn.execute(
                            text(
                                """
                                INSERT INTO hr."coreAliasReviewQueue" (
                                    "sourceRef", "branchId", "attendanceDate", "aliasRaw", "reasonCode", "statusCode"
                                ) VALUES ('Tuan_53.xlsx', :bid, :wd, :raw, :rc, 'OPEN')
                                """
                            ),
                            {"bid": b_id, "wd": wdate, "raw": r.employee_raw, "rc": reason},
                        )
                    continue

                tmpl = templates.get(_norm_shift(r.shift_code))
                if tmpl is None:
                    missing_templates[r.shift_code] += 1
                    continue
                tid, start_t, dur_min = tmpl
                p_start = datetime.datetime.combine(wdate, start_t, tzinfo=VN_TZ)
                p_end = p_start + datetime.timedelta(minutes=dur_min)

                try:
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                """
                                INSERT INTO hr."coreShiftAssignment" (
                                    "versionId", "employeeId", "templateId", "attendanceDate",
                                    "period", "origin", "workBranchId"
                                ) VALUES (
                                    :vid, :eid, :tid, :wd,
                                    tstzrange(:ps, :pe, '[)'), 'ROTATION', :bid
                                )
                                """
                            ),
                            {
                                "vid": vid,
                                "eid": int(emp_res["employeeId"]),
                                "tid": tid,
                                "wd": wdate,
                                "ps": p_start,
                                "pe": p_end,
                                "bid": b_id,
                            },
                        )
                        inserted_assign += 1
                except IntegrityError:
                    overlap_conflicts += 1

        wb.close()

    return {
        "aliases": alias_stats,
        "versions": versions,
        "totalParsed": total_parsed,
        "insertedAssignments": inserted_assign,
        "unresolvedCells": unresolved_cells,
        "missingTemplates": dict(missing_templates),
        "overlapConflicts": overlap_conflicts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load Week 53 Excel schedule into PG 18 (DRAFT, zero PII in Git)")
    parser.add_argument("--pg-url", default=os.environ.get("DATABASE_URL", "postgresql+psycopg2://127.0.0.1:5436/pmk_hr_local"))
    parser.add_argument("--alias-xlsx", type=Path, required=True)
    parser.add_argument("--week-xlsx", type=Path, required=True)
    args = parser.parse_args(argv)
    print(load_week53(args.pg_url, args.alias_xlsx, args.week_xlsx))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

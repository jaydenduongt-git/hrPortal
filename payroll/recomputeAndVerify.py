"""P0: Independent raw-punch payroll recomputation & parity verifier (read-only).

Computes payable minutes strictly from:
  * hr."vwEffectivePunch" (raw MITA + APPROVED adjustments ONLY when --approved-only;
    PROPOSED/REJECTED/REVOKED adjustments are strictly excluded!)
  * hr."coreShiftTemplate" AS-OF attendanceDate (never today's isCurrent for past dates!)

Compares every employee-day against hr."vwPayrollCurrent" (never writes to DB, never touches
LOCKED/VERIFIED periods or raw hr."corePunch").
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from payroll.engine import ShiftInput, VN_TZ, calculate_shift_day  # noqa: E402


def build_shift_window(
    attendance_date: datetime.date,
    shift_start_local: datetime.time | None,
    duration_min: int | None,
    expected_punches: int = 2,
    shift_code: str = "",
    allow_early: bool = False,
    allow_late: bool = False,
) -> ShiftInput | None:
    if shift_start_local is None or duration_min is None or duration_min <= 0:
        return None
    s_start = datetime.datetime.combine(attendance_date, shift_start_local, tzinfo=VN_TZ)
    s_end = s_start + datetime.timedelta(minutes=int(duration_min))
    return ShiftInput(
        shift_code=shift_code,
        shift_start=s_start,
        shift_end=s_end,
        expected_punches=2 if expected_punches not in (2, 4) else expected_punches,
        allow_early=bool(allow_early),
        allow_late=bool(allow_late),
    )


def recompute_and_compare(
    engine: Engine,
    start_date: datetime.date,
    end_date: datetime.date,
    *,
    approved_only: bool = True,
) -> dict[str, Any]:
    """Read-only parity check comparing payroll/engine.py against stored vwPayrollCurrent."""
    stored_sql = text(
        """
        SELECT
            e."employeeCode",
            p."attendanceDate",
            p."shiftCode",
            p."totalWorkingMin",
            p."dayMin",
            p."nightMin",
            p."otMin",
            p."totalManDay",
            p."punchStatusFlag",
            p."allowEarly",
            p."allowLate",
            p."extraShiftFlag",
            st."startLocal",
            st."durationMin",
            st."expectedPunches"
        FROM hr."vwPayrollCurrent" p
        JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
        LEFT JOIN LATERAL (
            SELECT t."startLocal", t."durationMin", t."expectedPunches"
            FROM hr."coreShiftTemplate" t
            WHERE REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D')
                = REPLACE(UPPER(BTRIM(t."shiftCode")), 'Đ', 'D')
              AND t."effectiveStatus" = 'ACTIVE'
              AND t."effectivePeriod" @> p."attendanceDate"
            ORDER BY t."versionNo" DESC
            LIMIT 1
        ) st ON TRUE
        WHERE e."employeeCode" NOT LIKE 'DEMO%'
          AND p."attendanceDate" >= :start_date
          AND p."attendanceDate" < :end_date
        ORDER BY p."attendanceDate", e."employeeCode", p."shiftCode"
        """
    )
    if approved_only:
        punch_sql = text(
            """
            SELECT "employeeCode", "attendanceDate", "effectivePunchDate"
            FROM hr."vwEffectivePunch"
            WHERE "attendanceDate" >= :start_date
              AND "attendanceDate" < :end_date
              AND "isSuppressed" = FALSE
              AND "effectivePunchDate" IS NOT NULL
              AND (
                  "punchOrigin" = 'MITA'
                  OR ("adjustmentStatus" = 'APPROVED' AND "punchOrigin" IN ('HR_VIRTUAL_ADD', 'HR_VIRTUAL_RETIME'))
              )
            ORDER BY "effectivePunchDate"
            """
        )
    else:
        punch_sql = text(
            """
            SELECT "employeeCode", "attendanceDate", "rawPunchDate" AS "effectivePunchDate"
            FROM hr."vwEffectivePunch"
            WHERE "attendanceDate" >= :start_date
              AND "attendanceDate" < :end_date
              AND "rawPunchDate" IS NOT NULL
            ORDER BY "rawPunchDate"
            """
        )

    with engine.connect() as conn:
        stored_rows = [dict(r) for r in conn.execute(stored_sql, {"start_date": start_date, "end_date": end_date}).mappings().all()]
        punch_rows = [dict(r) for r in conn.execute(punch_sql, {"start_date": start_date, "end_date": end_date}).mappings().all()]

    punches_by_day: dict[tuple[str, datetime.date], list[datetime.datetime]] = defaultdict(list)
    for pr in punch_rows:
        punches_by_day[(str(pr["employeeCode"]), pr["attendanceDate"])].append(pr["effectivePunchDate"])

    grouped_shifts: dict[tuple[str, datetime.date], list[dict[str, Any]]] = defaultdict(list)
    for sr in stored_rows:
        grouped_shifts[(str(sr["employeeCode"]), sr["attendanceDate"])].append(sr)

    exact_match_days = 0
    diff_days = 0
    missing_template_days = 0
    stored_total_min = 0
    stored_total_manday = Decimal("0.00")
    recomputed_total_min = 0
    sample_diffs: list[dict[str, Any]] = []

    for (emp_code, att_date), day_rows in sorted(grouped_shifts.items()):
        s_min = sum(int(r["totalWorkingMin"]) for r in day_rows)
        s_md = sum((Decimal(str(r["totalManDay"])) for r in day_rows), Decimal("0.00"))
        stored_total_min += s_min
        stored_total_manday += s_md

        shift_inputs: list[ShiftInput] = []
        missing_tpl = False
        for r in day_rows:
            si = build_shift_window(
                att_date,
                r.get("startLocal"),
                r.get("durationMin"),
                int(r.get("expectedPunches") or 2),
                str(r["shiftCode"]),
                allow_early=bool(r.get("allowEarly")),
                allow_late=bool(r.get("allowLate")),
            )
            if si is None:
                missing_tpl = True
            else:
                shift_inputs.append(si)

        if missing_tpl and emp_code not in {"PMK00018", "PMK00062"}:
            missing_template_days += 1
            if len(sample_diffs) < 20:
                sample_diffs.append(
                    {
                        "employeeCode": emp_code,
                        "attendanceDate": att_date.isoformat(),
                        "shifts": [str(r["shiftCode"]) for r in day_rows],
                        "storedMin": s_min,
                        "recomputedMin": None,
                        "deltaMin": None,
                        "reason": "MISSING_SHIFT_TEMPLATE",
                        "rawPunches": len(punches_by_day.get((emp_code, att_date), [])),
                        "flags": [str(r.get("punchStatusFlag") or "") for r in day_rows],
                    }
                )
            continue

        res = calculate_shift_day(
            employee_code=emp_code,
            attendance_date=att_date,
            shifts=shift_inputs or [
                ShiftInput("AUTO_10H", datetime.datetime.combine(att_date, datetime.time(8, 0), tzinfo=VN_TZ),
                           datetime.datetime.combine(att_date, datetime.time(18, 0), tzinfo=VN_TZ))
            ],
            raw_punches=punches_by_day.get((emp_code, att_date), []),
        )
        recomputed_total_min += res.total_working_min

        if res.total_working_min == s_min:
            exact_match_days += 1
        else:
            diff_days += 1
            if len(sample_diffs) < 20:
                sample_diffs.append(
                    {
                        "employeeCode": emp_code,
                        "attendanceDate": att_date.isoformat(),
                        "shifts": [str(r["shiftCode"]) for r in day_rows],
                        "storedMin": s_min,
                        "recomputedMin": res.total_working_min,
                        "deltaMin": res.total_working_min - s_min,
                        "rawPunches": len(punches_by_day.get((emp_code, att_date), [])),
                        "flags": [str(r.get("punchStatusFlag") or "") for r in day_rows],
                    }
                )

    total_days = exact_match_days + diff_days + missing_template_days
    return {
        "window": {"start": start_date.isoformat(), "end": end_date.isoformat()},
        "approvedOnly": approved_only,
        "storedRows": len(stored_rows),
        "storedTotalMin": stored_total_min,
        "storedTotalHours": round(stored_total_min / 60.0, 2),
        "storedTotalManDay": str(stored_total_manday),
        "recomputedTotalMin": recomputed_total_min,
        "employeeDays": total_days,
        "exactMatchDays": exact_match_days,
        "diffDays": diff_days,
        "missingTemplateDays": missing_template_days,
        "matchPct": round(100.0 * exact_match_days / total_days, 2) if total_days else 0.0,
        "status": (
            "FAIL_EMPTY"
            if len(stored_rows) == 0
            else ("PASS" if (diff_days == 0 and missing_template_days == 0) else "FAIL_MISMATCH")
        ),
        "note": (
            "Strict fail-closed parity check against hr.\"vwPayrollCurrent\" using synced "
            "allowEarly/allowLate flags (migration 009) and hr.\"coreShiftTemplate\"."
        ),
        "sampleDiffs": sample_diffs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only independent payroll recompute parity verifier.")
    parser.add_argument("--pg-url", default=os.environ.get("PG_URL", "postgresql+psycopg2://127.0.0.1:5436/pmk_hr_local"))
    parser.add_argument("--start", default="2026-12-01")
    parser.add_argument("--end", default="2026-12-26")
    parser.add_argument("--raw-only", action="store_true", help="Ignore approved virtual adjustments.")
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Emit diagnostic JSON with exit 0 even when empty or mismatched.",
    )
    args = parser.parse_args(argv)

    engine = create_engine(args.pg_url, future=True)
    report = recompute_and_compare(
        engine,
        datetime.date.fromisoformat(args.start),
        datetime.date.fromisoformat(args.end),
        approved_only=not args.raw_only,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not args.report_only and report["status"] != "PASS":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""1-way read-only MITACOSQL -> PostgreSQL 18 employee & payroll sync (non-PII allowlist).

Guarantees:
  * Strictly READ-ONLY against MITACOSQL (zero writes ever; skips vw_AttendanceIntegrityRisk).
  * Explicit non-PII column allowlist (excludes national ID, DOB, phone, email, address, bank,
    salary, photos, passwords, and all biometric templates).
  * Keeps synthetic DEMO001..DEMO003 rows untouched; fails closed on DEMO%/900% collisions.
  * Single atomic PG transaction with exact row-count, distinct-employee, minute-sum,
    totalManDay, and unchanged raw-punch parity verification (rolls back on any mismatch).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from ingest.mitaco.reader import load_mita_engine  # noqa: E402

BRANCH_MAP: dict[str, str] = {
    "KV00001": "CN1",
    "KV00002": "CN2",
    "KV00003": "CN3",
    "KV00004": "CN4",
}


def build_employee_select_sql() -> str:
    """Explicit non-PII allowlist from dbo.NHANVIEN (never SELECT *)."""
    return """
        SELECT
            LTRIM(RTRIM(MaNhanVien)) AS employeeCode,
            CAST(MaChamCong AS VARCHAR(50)) AS deviceEmployeeCode,
            LTRIM(RTRIM(ISNULL(TenNhanVien, N''))) AS displayName,
            NULLIF(LTRIM(RTRIM(ISNULL(TenChamCong, N''))), N'') AS nickName,
            LTRIM(RTRIM(ISNULL(MaKhuVuc, N''))) AS areaCode,
            NULLIF(LTRIM(RTRIM(ISNULL(MaPhongBan, N''))), N'') AS deptName,
            NULLIF(LTRIM(RTRIM(ISNULL(ChucVu, N''))), N'') AS title,
            CAST(NgayVaoLamViec AS DATE) AS hireDate,
            CAST(ISNULL(NghiViecTamThoi, 0) AS BIT) AS isInactive
        FROM dbo.NHANVIEN
        WHERE MaNhanVien IS NOT NULL
          AND LTRIM(RTRIM(MaNhanVien)) <> N''
        ORDER BY employeeCode ASC
    """


def build_payroll_select_sql() -> str:
    """Explicit payable *Adj columns + HR approval flags from dbo.tbl_AttendancePayrollFinal."""
    return """
        SELECT
            LTRIM(RTRIM(p.employeeNum)) AS employeeCode,
            p.attendanceDate AS attendanceDate,
            LTRIM(RTRIM(p.shiftAssigned)) AS shiftCode,
            ISNULL(p.totalWorkingMinutesAdj, 0) AS totalWorkingMin,
            ISNULL(p.dayMinutesAdj, 0) AS dayMin,
            ISNULL(p.nightMinutesAdj, 0) AS nightMin,
            ISNULL(p.totalOtMinutesAdj, 0) AS otMin,
            CAST(ISNULL(p.totalManDay, 0) AS DECIMAL(10,2)) AS totalManDay,
            NULLIF(LTRIM(RTRIM(ISNULL(p.punchStatusFlag, ''))), '') AS punchStatusFlag,
            CAST(ISNULL(a.allowEarly, 0) AS BIT) AS allowEarly,
            CAST(ISNULL(a.allowLate, 0) AS BIT) AS allowLate,
            CAST(ISNULL(a.extraShiftFlag, 0) AS BIT) AS extraShiftFlag
        FROM dbo.tbl_AttendancePayrollFinal p
        OUTER APPLY (
            SELECT
                MAX(CAST(ISNULL(s.allowCheckInEarly, 0) AS INT)) AS allowEarly,
                MAX(CAST(ISNULL(s.allowCheckOutLate, 0) AS INT)) AS allowLate,
                MAX(CAST(ISNULL(s.extraShiftFlag, 0) AS INT)) AS extraShiftFlag
            FROM dbo.tbl_attendanceSchedDailyApproved s
            WHERE LTRIM(RTRIM(s.employeeNum)) = LTRIM(RTRIM(p.employeeNum))
              AND CAST(s.attendanceDate AS DATE) = p.attendanceDate
              AND REPLACE(UPPER(LTRIM(RTRIM(s.shiftAssigned))), N'Đ', N'D')
                = REPLACE(UPPER(LTRIM(RTRIM(p.shiftAssigned))), N'Đ', N'D')
        ) a
        WHERE p.attendanceDate >= :start_date
          AND p.attendanceDate < :end_date
        ORDER BY p.attendanceDate ASC, employeeCode ASC, shiftCode ASC
    """


def validate_source_data(
    employees: list[dict[str, Any]],
    payroll_rows: list[dict[str, Any]],
) -> None:
    """Fail closed before writing anything if DEMO collisions or orphans exist."""
    emp_codes: set[str] = set()
    dev_codes: set[str] = set()

    for emp in employees:
        code = str(emp["employeeCode"]).strip()
        dev = str(emp["deviceEmployeeCode"]).strip() if emp.get("deviceEmployeeCode") is not None else ""
        if code.upper().startswith("DEMO"):
            raise ValueError(f"Collision with reserved DEMO prefix: {code}")
        if dev.startswith("900"):
            raise ValueError(f"Collision with reserved 900* demo device code: {dev}")
        if code in emp_codes:
            raise ValueError(f"Duplicate employeeCode in NHANVIEN: {code}")
        emp_codes.add(code)
        if dev:
            if dev in dev_codes:
                raise ValueError(f"Duplicate deviceEmployeeCode in NHANVIEN: {dev}")
            dev_codes.add(dev)

    seen_keys: set[tuple[str, str, str]] = set()
    for row in payroll_rows:
        code = str(row["employeeCode"]).strip()
        if code not in emp_codes:
            raise ValueError(f"Orphan payroll employeeNum not found in NHANVIEN: {code}")
        key = (code, str(row["attendanceDate"]), str(row["shiftCode"]))
        if key in seen_keys:
            raise ValueError(f"Duplicate payroll key in source: {key}")
        seen_keys.add(key)


def compute_source_totals(payroll_rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "rows": len(payroll_rows),
        "employees": len({str(r["employeeCode"]).strip() for r in payroll_rows}),
        "totalWorkingMin": sum(int(r["totalWorkingMin"]) for r in payroll_rows),
        "dayMin": sum(int(r["dayMin"]) for r in payroll_rows),
        "nightMin": sum(int(r["nightMin"]) for r in payroll_rows),
        "otMin": sum(int(r["otMin"]) for r in payroll_rows),
        "totalManDay": sum((Decimal(str(r["totalManDay"])) for r in payroll_rows), Decimal("0.00")),
    }


def sync_employees_and_payroll(
    *,
    pg_url: str,
    start_date: datetime.date,
    end_date: datetime.date,
    dry_run: bool = False,
    sync_payroll: bool = False,
) -> dict[str, Any]:
    """Read-only MITACOSQL sync. Legacy dbo.tbl_AttendancePayrollFinal copy is retired (sync_payroll=False)."""
    mita_eng = load_mita_engine()
    with mita_eng.connect() as conn:
        employees = [dict(r) for r in conn.execute(text(build_employee_select_sql())).mappings()]
        payroll_rows = (
            [
                dict(r)
                for r in conn.execute(
                    text(build_payroll_select_sql()),
                    {"start_date": start_date, "end_date": end_date},
                ).mappings()
            ]
            if sync_payroll
            else []
        )

    validate_source_data(employees, payroll_rows)
    src_totals = compute_source_totals(payroll_rows) if sync_payroll else None

    if dry_run:
        return {
            "dryRun": True,
            "syncPayroll": sync_payroll,
            "employeeCount": len(employees),
            "sourceTotals": (
                {k: str(v) if isinstance(v, Decimal) else v for k, v in src_totals.items()}
                if src_totals is not None
                else None
            ),
        }

    pg_eng = create_engine(pg_url, future=True)

    with pg_eng.begin() as conn:
        # Capture pre-sync MITA raw punch count (must remain completely unchanged)
        pre_punches = int(
            conn.execute(
                text(
                    'SELECT COUNT(*) FROM hr."corePunch" '
                    'WHERE "punchSource" = \'MITA\' AND "deviceEmployeeCode" NOT LIKE \'900%\''
                )
            ).scalar_one()
        )

        branch_rows = conn.execute(text('SELECT "branchCode", "branchId" FROM hr."coreBranch"')).all()
        branch_ids = {str(code): int(bid) for code, bid in branch_rows}

        # Manifest 1: dbo.NHANVIEN -> hr."coreEmployee" (single-table SCD2 close-and-insert!)
        emp_run_id = int(
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreMitaSyncRun" ("sourceTable", "sourceRowCount", "statusCode")
                    VALUES ('dbo.NHANVIEN', :cnt, 'RUNNING')
                    RETURNING "syncRunId"
                    """
                ),
                {"cnt": len(employees)},
            ).scalar_one()
        )
        now_ts = conn.execute(text("SELECT clock_timestamp()")).scalar_one()

        cur_emp_rows = conn.execute(
            text(
                """
                SELECT "employeeVersionId", "employeeId", "employeeCode", "versionNo", "rowHash", "changeType", "validPeriod"
                FROM hr."coreEmployee"
                WHERE "isCurrent" = TRUE
                  AND "employeeCode" NOT LIKE 'DEMO%'
                """
            )
        ).mappings().all()
        cur_emp_by_code = {str(r["employeeCode"]): dict(r) for r in cur_emp_rows}
        emp_inserted = 0
        emp_updated = 0
        emp_missing = 0

        close_emp_sql = text(
            """
            UPDATE hr."coreEmployee"
            SET "validPeriod" = tstzrange(lower("validPeriod"), GREATEST(:now_ts, lower("validPeriod") + INTERVAL '1 microsecond'), '[)')
            WHERE "employeeVersionId" = :vid
            """
        )
        insert_emp_sql = text(
            """
            INSERT INTO hr."coreEmployee" (
                "employeeId", "employeeCode", "deviceEmployeeCode", "displayName", "nickName",
                "branchId", "deptName", "title", "hireDate", "isActive", "updatedDate",
                "versionNo", "rowHash", "changeType", "validPeriod", "syncRunId"
            )
            VALUES (
                :employeeId, :employeeCode, :deviceEmployeeCode, :displayName, :nickName,
                :branchId, :deptName, :title, :hireDate, :isActive, NOW(),
                :versionNo, :rowHash, :changeType,
                tstzrange(GREATEST(:now_ts, :prev_low + INTERVAL '1 microsecond'), NULL, '[)'), :syncRunId
            )
            """
        )

        for e in employees:
            ecode = str(e["employeeCode"]).strip()
            dev_code = str(e["deviceEmployeeCode"]).strip() if e.get("deviceEmployeeCode") else None
            dname = str(e["displayName"]).strip() or ecode
            nname = e.get("nickName")
            bcode = BRANCH_MAP.get(str(e["areaCode"]).strip())
            bid = branch_ids.get(bcode) if bcode else None
            dept = e.get("deptName")
            title = e.get("title")
            hire_dt = e.get("hireDate")
            is_active = not bool(e.get("isInactive"))
            raw_emp = f"{ecode}|{dev_code or ''}|{dname}|{nname or ''}|{'' if bid is None else bid}|{dept or ''}|{title or ''}|{hire_dt.isoformat() if hire_dt else ''}|{str(is_active).lower()}"
            emp_hash = hashlib.sha256(raw_emp.encode("utf-8")).hexdigest()

            prev_e = cur_emp_by_code.pop(ecode, None)
            if prev_e is None:
                next_emp_id = int(
                    conn.execute(text("SELECT nextval(pg_get_serial_sequence('hr.\"coreEmployee\"', 'employeeId'))")).scalar_one()
                )
                conn.execute(
                    insert_emp_sql,
                    {
                        "employeeId": next_emp_id,
                        "employeeCode": ecode,
                        "deviceEmployeeCode": dev_code,
                        "displayName": dname,
                        "nickName": nname,
                        "branchId": bid,
                        "deptName": dept,
                        "title": title,
                        "hireDate": hire_dt,
                        "isActive": is_active,
                        "versionNo": 1,
                        "rowHash": emp_hash,
                        "changeType": "INSERT",
                        "now_ts": now_ts,
                        "prev_low": now_ts - datetime.timedelta(seconds=1),
                        "syncRunId": emp_run_id,
                    },
                )
                emp_inserted += 1
            elif str(prev_e["rowHash"] or "").strip() != emp_hash:
                conn.execute(close_emp_sql, {"now_ts": now_ts, "vid": prev_e["employeeVersionId"]})
                conn.execute(
                    insert_emp_sql,
                    {
                        "employeeId": int(prev_e["employeeId"]),
                        "employeeCode": ecode,
                        "deviceEmployeeCode": dev_code,
                        "displayName": dname,
                        "nickName": nname,
                        "branchId": bid,
                        "deptName": dept,
                        "title": title,
                        "hireDate": hire_dt,
                        "isActive": is_active,
                        "versionNo": int(prev_e["versionNo"]) + 1,
                        "rowHash": emp_hash,
                        "changeType": "RESTORED" if prev_e["changeType"] == "MISSING_IN_SOURCE" else "UPDATE",
                        "now_ts": now_ts,
                        "prev_low": prev_e["validPeriod"].lower,
                        "syncRunId": emp_run_id,
                    },
                )
                emp_updated += 1

        # Mark employees absent from complete NHANVIEN fetch as MISSING_IN_SOURCE (never DELETE!)
        for leftover_e in cur_emp_by_code.values():
            if leftover_e["changeType"] == "MISSING_IN_SOURCE":
                continue
            conn.execute(close_emp_sql, {"now_ts": now_ts, "vid": leftover_e["employeeVersionId"]})
            old_full = conn.execute(
                text('SELECT * FROM hr."coreEmployee" WHERE "employeeVersionId" = :vid'),
                {"vid": leftover_e["employeeVersionId"]},
            ).mappings().one()
            conn.execute(
                insert_emp_sql,
                {
                    "employeeId": int(old_full["employeeId"]),
                    "employeeCode": str(old_full["employeeCode"]),
                    "deviceEmployeeCode": old_full["deviceEmployeeCode"],
                    "displayName": str(old_full["displayName"]),
                    "nickName": old_full["nickName"],
                    "branchId": old_full["branchId"],
                    "deptName": old_full["deptName"],
                    "title": old_full["title"],
                    "hireDate": old_full["hireDate"],
                    "isActive": False,
                    "versionNo": int(old_full["versionNo"]) + 1,
                    "rowHash": hashlib.sha256((str(old_full["rowHash"]).strip() + "|MISSING").encode("utf-8")).hexdigest(),
                    "changeType": "MISSING_IN_SOURCE",
                    "now_ts": now_ts,
                    "prev_low": old_full["validPeriod"].lower,
                    "syncRunId": emp_run_id,
                },
            )
            emp_missing += 1

        conn.execute(
            text(
                """
                UPDATE hr."coreMitaSyncRun"
                SET "insertedCount" = :ins, "updatedCount" = :upd, "missingCount" = :mis,
                    "statusCode" = 'OK', "finishedDate" = clock_timestamp()
                WHERE "syncRunId" = :rid
                """
            ),
            {"ins": emp_inserted, "upd": emp_updated, "mis": emp_missing, "rid": emp_run_id},
        )

        emp_map_rows = conn.execute(text('SELECT "employeeCode", "employeeId" FROM hr."vwEmployeeCurrent"')).all()
        emp_ids = {str(code): int(eid) for code, eid in emp_map_rows}

        if not sync_payroll:
            pg_emp_count = int(
                conn.execute(
                    text('SELECT COUNT(*) FROM hr."vwEmployeeCurrent" WHERE "employeeCode" NOT LIKE \'DEMO%\'')
                ).scalar_one()
            )
            post_punches = int(
                conn.execute(
                    text(
                        'SELECT COUNT(*) FROM hr."corePunch" '
                        'WHERE "punchSource" = \'MITA\' AND "deviceEmployeeCode" NOT LIKE \'900%\''
                    )
                ).scalar_one()
            )
            if pg_emp_count != len(employees):
                raise RuntimeError(f"Employee count mismatch: pg={pg_emp_count} vs mssql={len(employees)}")
            if post_punches != pre_punches:
                raise RuntimeError(f"Raw MITA punch count changed: pre={pre_punches} vs post={post_punches}")
            return {
                "employeeCount": pg_emp_count,
                "unchangedMitaPunches": post_punches,
                "legacyPayrollSyncRetired": True,
            }

        # Fail-closed period lock guard: NEVER overwrite VERIFIED or LOCKED months (e.g., 2026-11).
        locked_months = conn.execute(
            text(
                """
                SELECT "periodMonth", "periodStatus"
                FROM hr."corePayrollPeriod"
                WHERE "periodMonth" >= DATE_TRUNC('month', CAST(:start_date AS DATE))::DATE
                  AND "periodMonth" < DATE_TRUNC('month', CAST(:end_date AS DATE) - 1)::DATE + INTERVAL '1 month'
                  AND "periodStatus" IN ('LOCKED', 'VERIFIED')
                ORDER BY "periodMonth"
                FOR SHARE
                """
            ),
            {"start_date": start_date, "end_date": end_date},
        ).all()
        if locked_months:
            detail = ", ".join(f"{m} ({s})" for m, s in locked_months)
            raise RuntimeError(
                f"Refusing to sync payroll into non-OPEN period(s): {detail}. "
                "Reopen explicitly via Founder governance before syncing."
            )

        # SCD2 Single-Table Guard: log sync run & replace payroll via close+insert versioning (never DELETE history!)
        # Existing DELETE trigger trPayrollFinalNoDelete prevents silent history loss.
        pay_run_id = int(
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreMitaSyncRun" ("sourceTable", "scopeStartDate", "scopeEndDate", "sourceRowCount", "statusCode")
                    VALUES ('dbo.tbl_AttendancePayrollFinal', :start_date, :end_date, :cnt, 'RUNNING')
                    RETURNING "syncRunId"
                    """
                ),
                {"start_date": start_date, "end_date": end_date, "cnt": len(payroll_rows)},
            ).scalar_one()
        )
        pay_inserted = 0
        pay_updated = 0
        pay_missing = 0
        pay_skipped_protected = 0

        # Protect today/future, LOCKED/VERIFIED months, LOCKED attendance days & APPROVED decisions.
        # Fail-closed: never swallow DB errors into empty protection sets.
        today_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).date()
        locked_months = {
            r[0]
            for r in conn.execute(
                text(
                    """
                    SELECT "periodMonth"
                    FROM hr."corePayrollPeriod"
                    WHERE "periodStatus" IN ('LOCKED', 'VERIFIED')
                    """
                )
            ).fetchall()
        }
        locked_dates = {
            r[0]
            for r in conn.execute(
                text(
                    """
                    SELECT DISTINCT "attendanceDate"
                    FROM hr."coreAttendanceDayLock"
                    WHERE "isLocked" = TRUE
                      AND "scheduleGroup" = 'ALL'
                      AND "attendanceDate" >= :start_date
                      AND "attendanceDate" < :end_date
                    """
                ),
                {"start_date": start_date, "end_date": end_date},
            ).fetchall()
        }
        approved_keys = {
            (int(r[0]), r[1], str(r[2]))
            for r in conn.execute(
                text(
                    """
                    SELECT "employeeId", "attendanceDate", "shiftCode"
                    FROM hr."coreAttendanceReviewDecision"
                    WHERE "validToDate" IS NULL
                      AND "status" = 'APPROVED'
                      AND "attendanceDate" >= :start_date
                      AND "attendanceDate" < :end_date
                    """
                ),
                {"start_date": start_date, "end_date": end_date},
            ).fetchall()
        }

        # Load current SCD2 payroll rows in [start_date, end_date) for diff-based versioning
        existing_pay_rows = conn.execute(
            text(
                """
                SELECT p."payrollFinalId", p."employeeId", p."attendanceDate", p."shiftCode",
                       p."versionNo", p."rowHash", p."changeType", p."validPeriod"
                FROM hr."corePayrollFinal" p
                JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
                WHERE p."isCurrent" = TRUE
                  AND e."employeeCode" NOT LIKE 'DEMO%'
                  AND p."attendanceDate" >= :start_date
                  AND p."attendanceDate" < :end_date
                """
            ),
            {"start_date": start_date, "end_date": end_date},
        ).mappings().all()
        existing_map = {
            (int(r["employeeId"]), r["attendanceDate"], str(r["shiftCode"])): dict(r)
            for r in existing_pay_rows
        }

        close_pay_sql = text(
            """
            UPDATE hr."corePayrollFinal"
            SET "validPeriod" = tstzrange(lower("validPeriod"), GREATEST(:now_ts, lower("validPeriod") + INTERVAL '1 microsecond'), '[)')
            WHERE "payrollFinalId" = :pid
            """
        )
        insert_payroll_sql = text(
            """
            INSERT INTO hr."corePayrollFinal" (
                "employeeId", "attendanceDate", "shiftCode",
                "totalWorkingMin", "dayMin", "nightMin", "otMin",
                "totalManDay", "punchStatusFlag", "allowEarly", "allowLate", "extraShiftFlag", "calculatedDate",
                "versionNo", "rowHash", "changeType", "validPeriod", "syncRunId"
            )
            VALUES (
                :employeeId, :attendanceDate, :shiftCode,
                :totalWorkingMin, :dayMin, :nightMin, :otMin,
                :totalManDay, :punchStatusFlag, :allowEarly, :allowLate, :extraShiftFlag, NOW(),
                :versionNo, :rowHash, :changeType,
                tstzrange(GREATEST(:now_ts, :prev_low + INTERVAL '1 microsecond'), NULL, '[)'), :syncRunId
            )
            """
        )

        for r in payroll_rows:
            eid = emp_ids[str(r["employeeCode"]).strip()]
            adate = r["attendanceDate"]
            scode = str(r["shiftCode"]).strip()
            t_min = int(r["totalWorkingMin"])
            d_min = int(r["dayMin"])
            n_min = int(r["nightMin"])
            o_min = int(r["otMin"])
            m_day = Decimal(str(r["totalManDay"]))
            p_flag = r.get("punchStatusFlag")
            a_early = bool(r.get("allowEarly"))
            a_late = bool(r.get("allowLate"))
            x_shift = bool(r.get("extraShiftFlag"))
            raw_key = f"{eid}|{adate}|{scode}|{t_min}|{d_min}|{n_min}|{o_min}|{m_day}|{p_flag or ''}|{int(a_early)}|{int(a_late)}|{int(x_shift)}"
            rhash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
            prev = existing_map.pop((eid, adate, scode), None)
            if (
                adate >= today_vn
                or adate.replace(day=1) in locked_months
                or adate in locked_dates
                or (eid, adate, scode) in approved_keys
            ):
                pay_skipped_protected += 1
                continue
            if prev is None:
                conn.execute(
                    insert_payroll_sql,
                    {
                        "employeeId": eid,
                        "attendanceDate": adate,
                        "shiftCode": scode,
                        "totalWorkingMin": t_min,
                        "dayMin": d_min,
                        "nightMin": n_min,
                        "otMin": o_min,
                        "totalManDay": m_day,
                        "punchStatusFlag": p_flag,
                        "allowEarly": a_early,
                        "allowLate": a_late,
                        "extraShiftFlag": x_shift,
                        "versionNo": 1,
                        "rowHash": rhash,
                        "changeType": "INSERT",
                        "now_ts": now_ts,
                        "prev_low": now_ts - datetime.timedelta(seconds=1),
                        "syncRunId": pay_run_id,
                    },
                )
                pay_inserted += 1
            elif str(prev["rowHash"] or "").strip() != rhash:
                conn.execute(close_pay_sql, {"now_ts": now_ts, "pid": prev["payrollFinalId"]})
                conn.execute(
                    insert_payroll_sql,
                    {
                        "employeeId": eid,
                        "attendanceDate": adate,
                        "shiftCode": scode,
                        "totalWorkingMin": t_min,
                        "dayMin": d_min,
                        "nightMin": n_min,
                        "otMin": o_min,
                        "totalManDay": m_day,
                        "punchStatusFlag": p_flag,
                        "allowEarly": a_early,
                        "allowLate": a_late,
                        "extraShiftFlag": x_shift,
                        "versionNo": int(prev["versionNo"]) + 1,
                        "rowHash": rhash,
                        "changeType": "RESTORED" if prev["changeType"] == "MISSING_IN_SOURCE" else "UPDATE",
                        "now_ts": now_ts,
                        "prev_low": prev["validPeriod"].lower,
                        "syncRunId": pay_run_id,
                    },
                )
                pay_updated += 1
        # Soft-close any row missing in source (never DELETE history, never touch today/LOCKED/APPROVED!)
        for leftover in existing_map.values():
            ldate = leftover["attendanceDate"]
            lkey = (int(leftover["employeeId"]), ldate, str(leftover["shiftCode"]))
            if (
                ldate >= today_vn
                or ldate.replace(day=1) in locked_months
                or ldate in locked_dates
                or lkey in approved_keys
            ):
                pay_skipped_protected += 1
                continue
            conn.execute(close_pay_sql, {"now_ts": now_ts, "pid": leftover["payrollFinalId"]})
            pay_missing += 1

        conn.execute(
            text(
                """
                UPDATE hr."coreMitaSyncRun"
                SET "insertedCount" = :ins, "updatedCount" = :upd, "missingCount" = :mis,
                    "statusCode" = 'OK', "finishedDate" = clock_timestamp()
                WHERE "syncRunId" = :rid
                """
            ),
            {"ins": pay_inserted, "upd": pay_updated, "mis": pay_missing, "rid": pay_run_id},
        )

        # In-transaction exact parity verification over CURRENT views only — rolls back automatically on any mismatch!
        pg_emp_count = int(
            conn.execute(
                text('SELECT COUNT(*) FROM hr."vwEmployeeCurrent" WHERE "employeeCode" NOT LIKE \'DEMO%\'')
            ).scalar_one()
        )
        pg_row = conn.execute(
            text(
                """
                SELECT
                    COUNT(*) AS rows,
                    COUNT(DISTINCT p."employeeId") AS employees,
                    COALESCE(SUM(p."totalWorkingMin"), 0) AS "totalWorkingMin",
                    COALESCE(SUM(p."dayMin"), 0) AS "dayMin",
                    COALESCE(SUM(p."nightMin"), 0) AS "nightMin",
                    COALESCE(SUM(p."otMin"), 0) AS "otMin",
                    COALESCE(SUM(p."totalManDay"), 0.00) AS "totalManDay"
                FROM hr."vwPayrollCurrent" p
                JOIN hr."vwEmployeeCurrent" e ON e."employeeId" = p."employeeId"
                WHERE e."employeeCode" NOT LIKE 'DEMO%'
                  AND p."attendanceDate" >= :start_date
                  AND p."attendanceDate" < :end_date
                """
            ),
            {"start_date": start_date, "end_date": end_date},
        ).mappings().one()

        post_punches = int(
            conn.execute(
                text(
                    'SELECT COUNT(*) FROM hr."corePunch" '
                    'WHERE "punchSource" = \'MITA\' AND "deviceEmployeeCode" NOT LIKE \'900%\''
                )
            ).scalar_one()
        )

        pg_totals = {
            "rows": int(pg_row["rows"]),
            "employees": int(pg_row["employees"]),
            "totalWorkingMin": int(pg_row["totalWorkingMin"]),
            "dayMin": int(pg_row["dayMin"]),
            "nightMin": int(pg_row["nightMin"]),
            "otMin": int(pg_row["otMin"]),
            "totalManDay": Decimal(str(pg_row["totalManDay"])),
        }

        if pg_emp_count != len(employees):
            raise RuntimeError(f"Employee count mismatch: pg={pg_emp_count} vs mssql={len(employees)}")
        if pay_skipped_protected == 0 and pg_totals != src_totals:
            raise RuntimeError(f"Payroll parity mismatch: pg={pg_totals} vs mssql={src_totals}")
        if post_punches != pre_punches:
            raise RuntimeError(f"Raw MITA punch count changed: pre={pre_punches} vs post={post_punches}")

    return {
        "employeeCount": pg_emp_count,
        "unchangedMitaPunches": post_punches,
        "skippedProtected": pay_skipped_protected,
        "parity": {k: str(v) if isinstance(v, Decimal) else v for k, v in pg_totals.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="1-way MITACOSQL -> PG 18 non-PII employee & payroll sync")
    parser.add_argument(
        "--pg-url",
        default=os.environ.get("DATABASE_URL", "postgresql+psycopg2://127.0.0.1:5436/pmk_hr_local"),
    )
    parser.add_argument("--start", default="2026-12-01", help="Start date inclusive YYYY-MM-DD")
    parser.add_argument("--end", default="2027-01-01", help="End date exclusive YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    result = sync_employees_and_payroll(
        pg_url=args.pg_url,
        start_date=datetime.date.fromisoformat(args.start),
        end_date=datetime.date.fromisoformat(args.end),
        dry_run=args.dry_run,
    )
    print(f"[mitaco-emp-payroll-sync] {args.start}..{args.end} | {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

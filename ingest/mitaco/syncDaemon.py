"""Background LAN Auto-Sync worker for MITACOSQL -> PostgreSQL 18.

Guarantees:
  * Strictly READ-ONLY against MITACOSQL (uses load_mita_engine() with assert_readonly_mita_sql).
  * Zero writes to MITA ever; never runs inside FastAPI --reload; FastAPI never imports ingest/.
  * Advisory lock prevents overlapping cycles.
  * Lightweight fingerprint probes (CheckInOut tracked by MAX(ID)+COUNT(*); reference/payroll tables
    by COUNT(*)+CHECKSUM_AGG(BINARY_CHECKSUM(...)) on non-PII columns only).
  * Runs ONLY the sync(s) whose source changed (or all when --full is passed).
  * Updates hr."coreMitaSourceFingerprint", hr."coreAgentHeartbeat", and hr."coreMitaSyncRequest".
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import select
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg2
from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from ingest.mitaco.reader import (  # noqa: E402
    WatermarkStore,
    load_mita_engine,
    sync_punches,
    sync_punches_since_id,
)
from ingest.mitaco.syncEmployeePayroll import sync_employees_and_payroll  # noqa: E402
from ingest.mitaco.syncShiftTemplates import fetch_mita_shifts, sync_shifts_to_pg  # noqa: E402

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
LOCK_KEY = "hr_mita_sync_daemon"
NOTIFY_CHANNEL = "mitaSync"
DEFAULT_STATE_DB = Path(__file__).resolve().parent / ".state.db"
DEFAULT_RECONCILE_DAYS = 45
logger = logging.getLogger("hrportal.syncDaemon")


def classify_day_status(
    mita_count: int,
    mita_metric: int,
    pg_count: int,
    pg_metric: int,
) -> str:
    """Deterministic per-day reconciliation status (same rules for punches & payroll)."""
    if mita_count == 0 and pg_count == 0:
        return "NO_MITA_DATA"
    if mita_count > 0 and pg_count == 0:
        return "MISSING"
    if mita_count == 0 and pg_count > 0:
        return "SOURCE_DELETED"
    if pg_count < mita_count:
        return "PARTIAL"
    if pg_count > mita_count:
        return "SOURCE_DELETED"
    if mita_metric != pg_metric:
        return "CHANGED"
    return "MATCHED"


def default_reconcile_window(
    today: datetime.date | None = None,
    days: int = DEFAULT_RECONCILE_DAYS,
) -> tuple[datetime.date, datetime.date]:
    ref = today or datetime.datetime.now(VN_TZ).date()
    return ref - datetime.timedelta(days=max(1, int(days)) - 1), ref + datetime.timedelta(days=1)


def build_day_probe_queries() -> dict[str, str]:
    """Read-only per-day aggregate queries on MITACOSQL (SUM(ID) / SUM(minutes), no BINARY_CHECKSUM)."""
    return {
        "dbo.CheckInOut": (
            "SELECT CAST(GioCham AS DATE) AS attendanceDate, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(ISNULL(SUM(CAST(ID AS BIGINT)), 0) AS BIGINT) AS metricValue, "
            "CAST(MAX(ID) AS BIGINT) AS maxId "
            "FROM dbo.CheckInOut "
            "WHERE GioCham >= :start_date AND GioCham < :end_date "
            "GROUP BY CAST(GioCham AS DATE)"
        ),
        "dbo.tbl_AttendancePayrollFinal": (
            "SELECT CAST(attendanceDate AS DATE) AS attendanceDate, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(ISNULL(SUM(CAST(ISNULL(totalWorkingMinutesAdj, 0) AS BIGINT)), 0) AS BIGINT) AS metricValue, "
            "CAST(NULL AS BIGINT) AS maxId "
            "FROM dbo.tbl_AttendancePayrollFinal "
            "WHERE attendanceDate >= :start_date AND attendanceDate < :end_date "
            "GROUP BY CAST(attendanceDate AS DATE)"
        ),
    }


def _fetch_pg_daily_aggregates(
    pg_eng,
    start_date: datetime.date,
    end_date: datetime.date,
) -> dict[str, dict[datetime.date, dict[str, int | None]]]:
    punch_sql = text(
        """
        SELECT
            ("punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS "attendanceDate",
            COUNT(*)::BIGINT AS "rowCount",
            COALESCE(SUM(COALESCE("sourceRowId", 0)), 0)::BIGINT AS "metricValue",
            MAX("sourceRowId")::BIGINT AS "maxId"
        FROM hr."corePunch"
        WHERE "punchSource" = 'MITA'
          AND "deviceEmployeeCode" NOT LIKE '900%'
          AND ("punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE >= :start_date
          AND ("punchDate" AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE < :end_date
        GROUP BY 1
        """
    )
    payroll_sql = text(
        """
        SELECT
            p."attendanceDate" AS "attendanceDate",
            COUNT(*)::BIGINT AS "rowCount",
            COALESCE(SUM(p."totalWorkingMin"), 0)::BIGINT AS "metricValue",
            NULL::BIGINT AS "maxId"
        FROM hr."corePayrollFinal" p
        JOIN hr."coreEmployee" e
          ON e."employeeId" = p."employeeId" AND e."isCurrent" = TRUE
        WHERE p."isCurrent" = TRUE
          AND e."employeeCode" NOT LIKE 'DEMO%'
          AND p."attendanceDate" >= :start_date
          AND p."attendanceDate" < :end_date
        GROUP BY 1
        """
    )
    params = {"start_date": start_date, "end_date": end_date}
    with pg_eng.connect() as conn:
        punch_rows = conn.execute(punch_sql, params).mappings().all()
        payroll_rows = conn.execute(payroll_sql, params).mappings().all()
    return {
        "dbo.CheckInOut": {
            r["attendanceDate"]: {
                "rowCount": int(r["rowCount"] or 0),
                "metricValue": int(r["metricValue"] or 0),
                "maxId": int(r["maxId"]) if r["maxId"] is not None else None,
            }
            for r in punch_rows
        },
        "dbo.tbl_AttendancePayrollFinal": {
            r["attendanceDate"]: {
                "rowCount": int(r["rowCount"] or 0),
                "metricValue": int(r["metricValue"] or 0),
                "maxId": None,
            }
            for r in payroll_rows
        },
    }


def _reconcile_and_save_days(
    pg_eng,
    start_date: datetime.date,
    end_date: datetime.date,
    *,
    mark_synced_dates: set[tuple[str, datetime.date]] | None = None,
) -> list[dict[str, Any]]:
    """Compare MITACOSQL vs PG per day (VN calendar) and upsert hr.\"coreMitaDayReconciliation\"."""
    mita_eng = load_mita_engine()
    queries = build_day_probe_queries()
    params = {"start_date": start_date, "end_date": end_date}
    mita_agg: dict[str, dict[datetime.date, dict[str, int | None]]] = {}
    with mita_eng.connect() as conn:
        for tbl, sql_str in queries.items():
            rows = conn.execute(text(sql_str), params).mappings().all()
            mita_agg[tbl] = {
                r["attendanceDate"]: {
                    "rowCount": int(r["rowCount"] or 0),
                    "metricValue": int(r["metricValue"] or 0),
                    "maxId": int(r["maxId"]) if r["maxId"] is not None else None,
                }
                for r in rows
            }

    pg_agg = _fetch_pg_daily_aggregates(pg_eng, start_date, end_date)
    synced_set = mark_synced_dates or set()
    records: list[dict[str, Any]] = []
    cur_d = start_date
    while cur_d < end_date:
        for tbl in ("dbo.CheckInOut", "dbo.tbl_AttendancePayrollFinal"):
            m = mita_agg[tbl].get(cur_d, {"rowCount": 0, "metricValue": 0, "maxId": None})
            p = pg_agg[tbl].get(cur_d, {"rowCount": 0, "metricValue": 0, "maxId": None})
            status_code = classify_day_status(
                int(m["rowCount"] or 0),
                int(m["metricValue"] or 0),
                int(p["rowCount"] or 0),
                int(p["metricValue"] or 0),
            )
            records.append(
                {
                    "sourceTable": tbl,
                    "attendanceDate": cur_d,
                    "mitaRowCount": int(m["rowCount"] or 0),
                    "pgRowCount": int(p["rowCount"] or 0),
                    "mitaMetric": int(m["metricValue"] or 0),
                    "pgMetric": int(p["metricValue"] or 0),
                    "mitaMaxId": m["maxId"],
                    "pgMaxId": p["maxId"],
                    "statusCode": status_code,
                    "didSync": (tbl, cur_d) in synced_set,
                }
            )
        cur_d += datetime.timedelta(days=1)

    upsert_sql = text(
        """
        INSERT INTO hr."coreMitaDayReconciliation" (
            "sourceTable", "attendanceDate", "mitaRowCount", "pgRowCount",
            "mitaMetric", "pgMetric", "mitaMaxId", "pgMaxId",
            "statusCode", "prevStatusCode", "prevChangedDate", "checkedDate", "lastSyncedDate"
        )
        VALUES (
            :sourceTable, :attendanceDate, :mitaRowCount, :pgRowCount,
            :mitaMetric, :pgMetric, :mitaMaxId, :pgMaxId,
            :statusCode, NULL, NULL, clock_timestamp(),
            CASE WHEN :didSync THEN clock_timestamp() ELSE NULL END
        )
        ON CONFLICT ("sourceTable", "attendanceDate") DO UPDATE SET
            "prevStatusCode" = CASE
                WHEN hr."coreMitaDayReconciliation"."statusCode" IS DISTINCT FROM EXCLUDED."statusCode"
                THEN hr."coreMitaDayReconciliation"."statusCode"
                ELSE hr."coreMitaDayReconciliation"."prevStatusCode"
            END,
            "prevChangedDate" = CASE
                WHEN hr."coreMitaDayReconciliation"."statusCode" IS DISTINCT FROM EXCLUDED."statusCode"
                THEN clock_timestamp()
                ELSE hr."coreMitaDayReconciliation"."prevChangedDate"
            END,
            "mitaRowCount" = EXCLUDED."mitaRowCount",
            "pgRowCount" = EXCLUDED."pgRowCount",
            "mitaMetric" = EXCLUDED."mitaMetric",
            "pgMetric" = EXCLUDED."pgMetric",
            "mitaMaxId" = EXCLUDED."mitaMaxId",
            "pgMaxId" = EXCLUDED."pgMaxId",
            "statusCode" = EXCLUDED."statusCode",
            "checkedDate" = clock_timestamp(),
            "lastSyncedDate" = CASE
                WHEN :didSync THEN clock_timestamp()
                ELSE hr."coreMitaDayReconciliation"."lastSyncedDate"
            END
        """
    )
    with pg_eng.begin() as conn:
        conn.execute(upsert_sql, records)
    return records


def default_payroll_window(today: datetime.date | None = None) -> tuple[datetime.date, datetime.date]:
    """Return exclusive [monday, today) covering the week of yesterday.

    Examples (Asia/Ho_Chi_Minh):
      - Monday  2026-12-28 -> yesterday is Sun 2026-12-27 -> [2026-12-21, 2026-12-28) (previous week)
      - Tuesday 2026-12-29 -> yesterday is Mon 2026-12-28 -> [2026-12-28, 2026-12-29) (current week Mon only)
      - Sun     2027-01-03 -> yesterday is Sat 2027-01-02 -> [2026-12-28, 2027-01-03) (Mon..Sat)
    NEVER includes today.
    """
    ref = today or datetime.datetime.now(VN_TZ).date()
    yesterday = ref - datetime.timedelta(days=1)
    monday = yesterday - datetime.timedelta(days=yesterday.weekday())
    return monday, ref


def build_probe_queries() -> dict[str, str]:
    """Read-only non-PII fingerprint queries against MITACOSQL."""
    return {
        "dbo.CheckInOut": (
            "SELECT CAST(ISNULL(MAX(ID), 0) AS BIGINT) AS maxId, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(NULL AS VARCHAR(64)) AS sourceChecksum "
            "FROM dbo.CheckInOut"
        ),
        "dbo.CaLamViecNew": (
            "SELECT CAST(NULL AS BIGINT) AS maxId, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(CHECKSUM_AGG(BINARY_CHECKSUM(CaLamViec, GioVaoLamViec, GioKetThucLamViec)) AS VARCHAR(64)) AS sourceChecksum "
            "FROM dbo.CaLamViecNew"
        ),
        "dbo.NHANVIEN": (
            "SELECT CAST(NULL AS BIGINT) AS maxId, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(CHECKSUM_AGG(BINARY_CHECKSUM(MaNhanVien, MaChamCong, TenNhanVien, TenChamCong, MaKhuVuc, MaPhongBan, ChucVu, NgayVaoLamViec, NghiViecTamThoi)) AS VARCHAR(64)) AS sourceChecksum "
            "FROM dbo.NHANVIEN"
        ),
        "dbo.tbl_AttendancePayrollFinal": (
            "SELECT CAST(NULL AS BIGINT) AS maxId, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(CHECKSUM_AGG(BINARY_CHECKSUM(employeeNum, attendanceDate, shiftAssigned, totalWorkingMinutesAdj, dayMinutesAdj, nightMinutesAdj, totalOtMinutesAdj, totalManDay, punchStatusFlag)) AS VARCHAR(64)) AS sourceChecksum "
            "FROM dbo.tbl_AttendancePayrollFinal "
            "WHERE attendanceDate >= :start_date AND attendanceDate < :end_date"
        ),
        "dbo.tbl_attendanceSchedDailyApproved": (
            "SELECT CAST(NULL AS BIGINT) AS maxId, "
            "CAST(COUNT(*) AS BIGINT) AS [rowCount], "
            "CAST(CHECKSUM_AGG(BINARY_CHECKSUM(employeeNum, attendanceDate, shiftAssigned, allowCheckInEarly, allowCheckOutLate, extraShiftFlag)) AS VARCHAR(64)) AS sourceChecksum "
            "FROM dbo.tbl_attendanceSchedDailyApproved "
            "WHERE attendanceDate >= :start_date AND attendanceDate < :end_date"
        ),
    }


def _norm_fp(fp: dict[str, Any]) -> tuple[int | None, int, str | None]:
    max_id = int(fp["maxId"]) if fp.get("maxId") is not None else None
    row_count = int(fp.get("rowCount") or 0)
    checksum = str(fp["sourceChecksum"]).strip() if fp.get("sourceChecksum") is not None else None
    return (max_id, row_count, checksum)


def diff_fingerprints(
    prev_map: dict[str, dict[str, Any]],
    curr_map: dict[str, dict[str, Any]],
    *,
    force_all: bool = False,
) -> list[str]:
    """Return sorted list of source tables whose fingerprint changed."""
    if force_all:
        return sorted(curr_map.keys())
    changed: list[str] = []
    for tbl in sorted(curr_map.keys()):
        if tbl not in prev_map or _norm_fp(prev_map[tbl]) != _norm_fp(curr_map[tbl]):
            changed.append(tbl)
    return changed


def probe_mita_fingerprints(
    start_date: datetime.date,
    end_date: datetime.date,
) -> dict[str, dict[str, Any]]:
    """Execute lightweight read-only fingerprint queries against MITACOSQL."""
    eng = load_mita_engine()
    queries = build_probe_queries()
    out: dict[str, dict[str, Any]] = {}
    params = {"start_date": start_date, "end_date": end_date}
    with eng.connect() as conn:
        for tbl, sql_str in queries.items():
            row = conn.execute(text(sql_str), params).mappings().one()
            out[tbl] = {
                "sourceTable": tbl,
                "maxId": int(row["maxId"]) if row["maxId"] is not None else None,
                "rowCount": int(row["rowCount"] or 0),
                "sourceChecksum": str(row["sourceChecksum"]).strip() if row["sourceChecksum"] is not None else None,
            }
    return out


def _load_prev_fingerprints(pg_eng) -> dict[str, dict[str, Any]]:
    with pg_eng.connect() as conn:
        rows = conn.execute(
            text(
                'SELECT "sourceTable", "maxId", "rowCount", "sourceChecksum" '
                'FROM hr."coreMitaSourceFingerprint"'
            )
        ).mappings().all()
    return {str(r["sourceTable"]): dict(r) for r in rows}


def _save_fingerprints(pg_eng, curr_map: dict[str, dict[str, Any]], changed: set[str]) -> None:
    sql = text(
        """
        INSERT INTO hr."coreMitaSourceFingerprint" (
            "sourceTable", "maxId", "rowCount", "sourceChecksum", "checkedDate", "lastChangedDate"
        )
        VALUES (
            :sourceTable, :maxId, :rowCount, :sourceChecksum, clock_timestamp(),
            CASE WHEN :didChange THEN clock_timestamp() ELSE NULL END
        )
        ON CONFLICT ("sourceTable") DO UPDATE SET
            "maxId" = EXCLUDED."maxId",
            "rowCount" = EXCLUDED."rowCount",
            "sourceChecksum" = EXCLUDED."sourceChecksum",
            "checkedDate" = clock_timestamp(),
            "lastChangedDate" = CASE
                WHEN :didChange THEN clock_timestamp()
                ELSE hr."coreMitaSourceFingerprint"."lastChangedDate"
            END
        """
    )
    payload = [
        {**fp, "didChange": tbl in changed}
        for tbl, fp in curr_map.items()
    ]
    with pg_eng.begin() as conn:
        conn.execute(sql, payload)


def _record_heartbeat(pg_eng, *, pushed_count: int, status: str, agent_name: str = "mitaco-lan-reader") -> None:
    with pg_eng.begin() as conn:
        wm = conn.execute(
            text(
                'SELECT MAX("watermarkDate") FROM hr."coreAgentHeartbeat" WHERE "agentName" = :agent'
            ),
            {"agent": agent_name},
        ).scalar_one()
        conn.execute(
            text(
                """
                INSERT INTO hr."coreAgentHeartbeat" ("agentName", "watermarkDate", "pushedCount", "status")
                VALUES (:agentName, :watermarkDate, :pushedCount, :status)
                """
            ),
            {
                "agentName": agent_name,
                "watermarkDate": wm,
                "pushedCount": int(pushed_count),
                "status": status,
            },
        )


def filter_open_payroll_dates(
    dates: list[datetime.date],
    protected_months: set[datetime.date],
    locked_dates: set[datetime.date] | None = None,
    today: datetime.date | None = None,
) -> tuple[list[datetime.date], list[datetime.date]]:
    """Split candidate dates into (open_dates, skipped_dates).

    Excludes:
      1. Today or any future date (>= today in Asia/Ho_Chi_Minh).
      2. Dates in a LOCKED / VERIFIED payroll month.
      3. Dates explicitly locked in hr."coreAttendanceDayLock".
    """
    ref = today or datetime.datetime.now(VN_TZ).date()
    day_locks = locked_dates or set()
    open_d: list[datetime.date] = []
    prot_d: list[datetime.date] = []
    for d in sorted(set(dates)):
        if d >= ref or d.replace(day=1) in protected_months or d in day_locks:
            prot_d.append(d)
        else:
            open_d.append(d)
    return open_d, prot_d


def check_target_week_all_approved(
    group_statuses: dict[tuple[str, str], str] | dict[str, str],
    required_branches: tuple[str, ...] = ("CN1", "CN2", "CN3", "CN4"),
    required_groups: tuple[str, ...] = ("KHO_HANG", "BAN_HANG"),
) -> tuple[bool, list[str]]:
    """Return (all_approved, pending_labels) requiring every (branch, scheduleGroup) to be APPROVED."""
    pending: list[str] = []
    for bc in required_branches:
        for sg in required_groups:
            val = group_statuses.get((bc, sg), "")  # type: ignore[arg-type]
            if str(val).strip().upper() != "APPROVED":
                label = "Kho" if sg == "KHO_HANG" else "Bán"
                pending.append(f"{label}:{bc}")
    return len(pending) == 0, pending


def _load_target_week_approval_statuses(pg_eng, week_monday: datetime.date) -> dict[tuple[str, str], str]:
    with pg_eng.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT DISTINCT ON ("branchCode", "scheduleGroup")
                    "branchCode", "scheduleGroup", "approvalStatus"
                FROM hr."vwScheduleGroupApprovals"
                WHERE "periodStart" = :ps
                ORDER BY "branchCode" ASC, "scheduleGroup" ASC, "versionId" DESC
                """
            ),
            {"ps": week_monday},
        ).mappings().all()
    return {
        (str(r["branchCode"]).strip().upper(), str(r["scheduleGroup"]).strip().upper()): str(
            r["approvalStatus"] or ""
        )
        .strip()
        .upper()
        for r in rows
    }


def _load_locked_attendance_dates(pg_eng) -> set[datetime.date]:
    try:
        with pg_eng.connect() as conn:
            rows = conn.execute(
                text(
                    'SELECT DISTINCT "attendanceDate" FROM hr."coreAttendanceDayLock" '
                    'WHERE "isLocked" = TRUE AND "scheduleGroup" = \'ALL\''
                )
            ).fetchall()
        return {r[0] for r in rows}
    except Exception:
        return set()


def _load_protected_payroll_months(pg_eng) -> set[datetime.date]:
    with pg_eng.connect() as conn:
        rows = conn.execute(
            text(
                'SELECT "periodMonth" FROM hr."corePayrollPeriod" '
                "WHERE \"periodStatus\" IN ('LOCKED', 'VERIFIED')"
            )
        ).fetchall()
    return {r[0] for r in rows}


def _claim_pending_request(pg_eng) -> dict[str, Any] | None:
    with pg_eng.begin() as conn:
        row = conn.execute(
            text(
                """
                WITH target AS (
                    SELECT "requestId"
                    FROM hr."coreMitaSyncRequest"
                    WHERE "statusCode" = 'PENDING'
                    ORDER BY "requestedDate" ASC, "requestId" ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE hr."coreMitaSyncRequest" r
                SET "statusCode" = 'CLAIMED',
                    "claimedDate" = clock_timestamp()
                FROM target
                WHERE r."requestId" = target."requestId"
                RETURNING r."requestId", r."scopeStartDate", r."scopeEndDate"
                """
            )
        ).mappings().first()
    return dict(row) if row else None


def _finish_request(
    pg_eng,
    request_id: int,
    *,
    status_code: str,
    changed_sources: list[str],
    error_message: str | None = None,
) -> None:
    with pg_eng.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE hr."coreMitaSyncRequest"
                SET "statusCode" = :statusCode,
                    "changedSources" = :changedSources,
                    "finishedDate" = clock_timestamp(),
                    "errorMessage" = :errorMessage
                WHERE "requestId" = :requestId
                """
            ),
            {
                "requestId": request_id,
                "statusCode": status_code,
                "changedSources": ",".join(changed_sources) if changed_sources else "NONE",
                "errorMessage": error_message[:2000] if error_message else None,
            },
        )


def run_sync_cycle(
    *,
    pg_url: str,
    state_db: Path = DEFAULT_STATE_DB,
    start_date: datetime.date | None = None,
    end_date: datetime.date | None = None,
    force_all: bool = False,
    replay_hours: int = 72,
) -> dict[str, Any]:
    """Run one locked, fail-closed probe + selective sync cycle."""
    win_start, win_end = default_payroll_window()
    p_start = start_date or win_start
    p_end = end_date or win_end

    pg_eng = create_engine(pg_url, future=True)
    with pg_eng.connect() as lock_conn:
        got_lock = bool(
            lock_conn.execute(
                text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"),
                {"k": LOCK_KEY},
            ).scalar_one()
        )
        if not got_lock:
            logger.info("Another syncDaemon cycle holds the advisory lock; skipping.")
            return {"status": "LOCKED_SKIP", "changedSources": []}

        claimed = _claim_pending_request(pg_eng)
        request_id = int(claimed["requestId"]) if claimed else None
        req_scope_start = claimed.get("scopeStartDate") if claimed else None
        req_scope_end = claimed.get("scopeEndDate") if claimed else None
        has_explicit_scope = bool(req_scope_start and req_scope_end)

        changed: list[str] = []
        results: dict[str, Any] = {}
        pushed_total = 0
        synced_day_keys: set[tuple[str, datetime.date]] = set()

        try:
            # Defense-in-depth gate: ALL 8 (CN1..CN4 x KHO_HANG/BAN_HANG) pairs must be APPROVED (never bypassed by --full)
            grp_statuses = _load_target_week_approval_statuses(pg_eng, win_start)
            all_ok, pending_items = check_target_week_all_approved(grp_statuses)
            if not all_ok:
                logger.warning(
                    "Sync blocked: week %s not fully approved. Pending: %s",
                    win_start.isoformat(),
                    pending_items,
                )
                if request_id is not None:
                    _finish_request(
                        pg_eng,
                        request_id,
                        status_code="ERROR",
                        changed_sources=[],
                        error_message=f"Cần duyệt đủ Kho Hàng & Bán Hàng CN1–CN4 tuần {win_start.isoformat()} (chưa duyệt: {', '.join(pending_items)})",
                    )
                return {
                    "status": "BLOCKED_SCHEDULE_UNAPPROVED",
                    "weekStart": win_start.isoformat(),
                    "pendingBranches": pending_items,
                    "changedSources": [],
                }

            # Determine reconciliation window (45 days rolling or explicit override)
            rec_start, rec_end = default_reconcile_window()
            if start_date and end_date:
                rec_start, rec_end = start_date, end_date
            if req_scope_start and req_scope_end:
                rec_start = min(rec_start, req_scope_start)
                rec_end = max(rec_end, req_scope_end + datetime.timedelta(days=1))

            # Pre-sync per-day reconciliation
            pre_recon = _reconcile_and_save_days(pg_eng, rec_start, rec_end)
            gap_punch_dates = sorted(
                r["attendanceDate"]
                for r in pre_recon
                if r["sourceTable"] == "dbo.CheckInOut" and r["statusCode"] in {"MISSING", "PARTIAL", "CHANGED"}
            )
            gap_payroll_dates = sorted(
                r["attendanceDate"]
                for r in pre_recon
                if r["sourceTable"] == "dbo.tbl_AttendancePayrollFinal"
                and r["statusCode"] in {"MISSING", "PARTIAL", "CHANGED"}
            )

            prev_fp = _load_prev_fingerprints(pg_eng)
            # Probe fingerprints over the full reconciliation window (45d) so older approval-flag edits are caught
            fp_start = min(p_start, rec_start)
            fp_end = max(p_end, rec_end)
            curr_fp = probe_mita_fingerprints(fp_start, fp_end)
            changed = diff_fingerprints(prev_fp, curr_fp, force_all=(force_all or has_explicit_scope))
            changed_set = set(changed)
            logger.info(
                "Probe complete. changed=%s gap_punch_days=%d gap_payroll_days=%d",
                changed or ["NONE"],
                len(gap_punch_dates),
                len(gap_payroll_dates),
            )

            # 1a. Always pull any new MITA punch by ID (never loses late offline punches with old GioCham!)
            with pg_eng.connect() as conn:
                pg_max_id = int(
                    conn.execute(
                        text(
                            'SELECT COALESCE(MAX("sourceRowId"), 0) '
                            'FROM hr."corePunch" WHERE "punchSource" = \'MITA\''
                        )
                    ).scalar_one()
                )
            res_id = sync_punches_since_id(pg_url=pg_url, min_id=pg_max_id)
            if int(res_id.get("insertedCount", 0)) > 0:
                results["punchesById"] = res_id
                pushed_total += int(res_id.get("insertedCount", 0))

            # 1b. Date-targeted punch sync for any gap days or explicit UI request scope
            punch_sync_start: datetime.date | None = None
            punch_sync_end: datetime.date | None = None
            if req_scope_start and req_scope_end:
                punch_sync_start, punch_sync_end = req_scope_start, req_scope_end + datetime.timedelta(days=1)
            elif gap_punch_dates:
                punch_sync_start, punch_sync_end = gap_punch_dates[0], gap_punch_dates[-1] + datetime.timedelta(days=1)
            elif "dbo.CheckInOut" in changed_set:
                store = WatermarkStore(state_db)
                now_vn = datetime.datetime.now(VN_TZ)
                wm = store.get("mitaco-lan-reader")
                s_dt = (wm - datetime.timedelta(hours=replay_hours)) if wm else (now_vn - datetime.timedelta(hours=replay_hours))
                e_dt = now_vn + datetime.timedelta(minutes=5)
                res_p = sync_punches(pg_url=pg_url, start_dt=s_dt, end_dt=e_dt, state_db=state_db, advance_watermark=True)
                results["punches"] = res_p
                pushed_total += int(res_p.get("insertedCount", 0))

            if punch_sync_start and punch_sync_end:
                today_vn = datetime.datetime.now(VN_TZ).date()
                punch_sync_end = min(punch_sync_end, today_vn)
                if punch_sync_start < punch_sync_end:
                    res_p = sync_punches(
                        pg_url=pg_url,
                        start_dt=datetime.datetime.combine(punch_sync_start, datetime.time.min, tzinfo=VN_TZ),
                        end_dt=datetime.datetime.combine(punch_sync_end, datetime.time.min, tzinfo=VN_TZ),
                        state_db=state_db,
                        advance_watermark=False,
                    )
                    results["punchesByDay"] = res_p
                    pushed_total += int(res_p.get("insertedCount", 0))
                    d = punch_sync_start
                    while d < punch_sync_end:
                        synced_day_keys.add(("dbo.CheckInOut", d))
                        d += datetime.timedelta(days=1)

            # 2. Shift templates (SCD2) — dbo.tbl_ShiftPunchRules retired in Slice 2A (PG owns expectedPunches)
            if "dbo.CaLamViecNew" in changed_set:
                shifts = fetch_mita_shifts()
                res_s = sync_shifts_to_pg(pg_url, shifts)
                results["shifts"] = res_s

            # 3. Employees & payroll + approval rule flags (SCD2) — NEVER pull today, LOCKED days, or LOCKED/VERIFIED months
            today_vn = datetime.datetime.now(VN_TZ).date()
            protected_months = _load_protected_payroll_months(pg_eng)
            locked_days = _load_locked_attendance_dates(pg_eng)
            open_gap_payroll, skipped_protected_dates = filter_open_payroll_dates(
                gap_payroll_dates, protected_months, locked_dates=locked_days, today=today_vn
            )
            if skipped_protected_dates:
                logger.warning(
                    "Skipping %d payroll gap day(s) (>= today, LOCKED day, or LOCKED/VERIFIED month): %s",
                    len(skipped_protected_dates),
                    [d.isoformat() for d in skipped_protected_dates[:5]],
                )
                results["skippedProtectedDates"] = [d.isoformat() for d in skipped_protected_dates]

            pay_sync_start = p_start
            pay_sync_end = min(p_end, today_vn)
            need_payroll_sync = bool(
                open_gap_payroll
                or has_explicit_scope
                or (changed_set & {"dbo.NHANVIEN", "dbo.tbl_AttendancePayrollFinal", "dbo.tbl_attendanceSchedDailyApproved"})
            )
            if req_scope_start and req_scope_end:
                pay_sync_start = req_scope_start
                pay_sync_end = min(req_scope_end + datetime.timedelta(days=1), today_vn)
            elif open_gap_payroll:
                pay_sync_start = min(pay_sync_start, open_gap_payroll[0])
                pay_sync_end = min(max(pay_sync_end, open_gap_payroll[-1] + datetime.timedelta(days=1)), today_vn)

            # Filter out today/future, LOCKED days, and LOCKED/VERIFIED months inside [pay_sync_start, pay_sync_end)
            candidate_pay_days = []
            cd = pay_sync_start
            while cd < pay_sync_end:
                candidate_pay_days.append(cd)
                cd += datetime.timedelta(days=1)
            safe_pay_days, clamped_protected = filter_open_payroll_dates(
                candidate_pay_days, protected_months, locked_dates=locked_days, today=today_vn
            )
            if clamped_protected and "skippedProtectedDates" not in results:
                results["skippedProtectedDates"] = [d.isoformat() for d in clamped_protected]

            if need_payroll_sync and safe_pay_days:
                eff_start = safe_pay_days[0]
                eff_end = safe_pay_days[-1] + datetime.timedelta(days=1)
                res_ep = sync_employees_and_payroll(
                    pg_url=pg_url,
                    start_date=eff_start,
                    end_date=eff_end,
                    dry_run=False,
                )
                results["employeesAndPayroll"] = res_ep
                for d in safe_pay_days:
                    synced_day_keys.add(("dbo.tbl_AttendancePayrollFinal", d))

            _save_fingerprints(pg_eng, curr_fp, changed_set)

            # Post-sync reconciliation (records exact Before -> After transition!)
            post_recon = _reconcile_and_save_days(
                pg_eng,
                rec_start,
                rec_end,
                mark_synced_dates=synced_day_keys if synced_day_keys else None,
            )
            remaining_gaps = sum(1 for r in post_recon if r["statusCode"] in {"MISSING", "PARTIAL", "CHANGED"})

            # Always emit a heartbeat so topbar badge reflects fresh probe even with 0 changes
            if "punches" not in results and "punchesByDay" not in results and "punchesById" not in results:
                _record_heartbeat(pg_eng, pushed_count=pushed_total, status="OK")

            if request_id is not None:
                _finish_request(
                    pg_eng,
                    request_id,
                    status_code="OK",
                    changed_sources=changed,
                )

            return {
                "status": "OK",
                "requestId": request_id,
                "changedSources": changed,
                "preGapDays": len(set(gap_punch_dates) | set(gap_payroll_dates)),
                "remainingGapRows": remaining_gaps,
                "results": results,
            }
        except Exception as exc:
            logger.exception("syncDaemon cycle failed")
            _record_heartbeat(pg_eng, pushed_count=0, status="ERROR")
            if request_id is not None:
                _finish_request(
                    pg_eng,
                    request_id,
                    status_code="FAILED",
                    changed_sources=changed,
                    error_message=str(exc),
                )
            raise
        finally:
            lock_conn.execute(
                text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"),
                {"k": LOCK_KEY},
            )


def _sqlalchemy_to_psycopg2_dsn(pg_url: str) -> str:
    return pg_url.replace("postgresql+psycopg2://", "postgresql://", 1)


def run_daemon(
    *,
    pg_url: str,
    state_db: Path,
    poll_seconds: int = 300,
    replay_hours: int = 72,
) -> None:
    """Listen on PostgreSQL NOTIFY 'mitaSync' with periodic fallback polling."""
    dsn = _sqlalchemy_to_psycopg2_dsn(pg_url)
    logger.info("Starting syncDaemon (LISTEN %s, poll=%ds)", NOTIFY_CHANNEL, poll_seconds)
    conn = psycopg2.connect(dsn)
    conn.set_isolation_level(psycopg2.extensions.ISOLATION_LEVEL_AUTOCOMMIT)
    with conn.cursor() as cur:
        cur.execute(f'LISTEN "{NOTIFY_CHANNEL}";')

    try:
        while True:
            try:
                run_sync_cycle(pg_url=pg_url, state_db=state_db, replay_hours=replay_hours)
            except Exception:
                logger.exception("Cycle error in daemon loop; continuing after wait.")
            if select.select([conn], [], [], poll_seconds) != ([], [], []):
                conn.poll()
                while conn.notifies:
                    note = conn.notifies.pop(0)
                    logger.info("Received NOTIFY %s payload=%s", note.channel, note.payload)
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Read-only MITACOSQL -> PostgreSQL 18 auto-sync daemon")
    parser.add_argument(
        "--pg-url",
        default=os.environ.get("DATABASE_URL", "postgresql+psycopg2://127.0.0.1:5436/pmk_hr_local"),
    )
    parser.add_argument("--state-db", default=str(DEFAULT_STATE_DB))
    parser.add_argument("--once", action="store_true", help="Run a single probe+sync cycle and exit")
    parser.add_argument("--daemon", action="store_true", help="Run continuous LISTEN/poll daemon")
    parser.add_argument("--full", action="store_true", help="Force sync all source tables regardless of fingerprints")
    parser.add_argument("--poll-seconds", type=int, default=300)
    parser.add_argument("--replay-hours", type=int, default=72)
    parser.add_argument("--start", help="Optional payroll window start YYYY-MM-DD")
    parser.add_argument("--end", help="Optional payroll window end YYYY-MM-DD (exclusive)")
    args = parser.parse_args(argv)

    if args.daemon:
        run_daemon(
            pg_url=args.pg_url,
            state_db=Path(args.state_db),
            poll_seconds=max(30, args.poll_seconds),
            replay_hours=args.replay_hours,
        )
        return 0

    s_date = datetime.date.fromisoformat(args.start) if args.start else None
    e_date = datetime.date.fromisoformat(args.end) if args.end else None
    result = run_sync_cycle(
        pg_url=args.pg_url,
        state_db=Path(args.state_db),
        start_date=s_date,
        end_date=e_date,
        force_all=args.full,
        replay_hours=args.replay_hours,
    )
    print(f"[sync-daemon] {result}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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

from ingest.mitaco.reader import WatermarkStore, load_mita_engine, sync_punches  # noqa: E402
from ingest.mitaco.syncEmployeePayroll import sync_employees_and_payroll  # noqa: E402
from ingest.mitaco.syncShiftTemplates import fetch_mita_shifts, sync_shifts_to_pg  # noqa: E402

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
LOCK_KEY = "hr_mita_sync_daemon"
NOTIFY_CHANNEL = "mitaSync"
DEFAULT_STATE_DB = Path(__file__).resolve().parent / ".state.db"
logger = logging.getLogger("hrportal.syncDaemon")


def default_payroll_window(today: datetime.date | None = None) -> tuple[datetime.date, datetime.date]:
    ref = today or datetime.datetime.now(VN_TZ).date()
    start = ref.replace(day=1)
    end = ref + datetime.timedelta(days=2)
    return start, end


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
            "CAST(CHECKSUM_AGG(BINARY_CHECKSUM(MaNhanVien, MaChamCong, TenNhanVien, MaKhuVuc, MaPhongBan, ChucVu, NgayVaoLamViec, NghiViecTamThoi)) AS VARCHAR(64)) AS sourceChecksum "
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


def _claim_pending_request(pg_eng) -> int | None:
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
                RETURNING r."requestId"
                """
            )
        ).fetchone()
    return int(row[0]) if row else None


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

        request_id = _claim_pending_request(pg_eng)
        changed: list[str] = []
        results: dict[str, Any] = {}
        pushed_total = 0

        try:
            prev_fp = _load_prev_fingerprints(pg_eng)
            curr_fp = probe_mita_fingerprints(p_start, p_end)
            changed = diff_fingerprints(prev_fp, curr_fp, force_all=force_all)
            changed_set = set(changed)
            logger.info("Probe complete. changed=%s", changed or ["NONE"])

            # 1. Raw punches (tracked by MAX(ID)+COUNT(*), never timestamp alone)
            if "dbo.CheckInOut" in changed_set:
                store = WatermarkStore(state_db)
                now_vn = datetime.datetime.now(VN_TZ)
                wm = store.get("mitaco-lan-reader")
                s_dt = (wm - datetime.timedelta(hours=replay_hours)) if wm else (now_vn - datetime.timedelta(hours=replay_hours))
                e_dt = now_vn + datetime.timedelta(minutes=5)
                res_p = sync_punches(
                    pg_url=pg_url,
                    start_dt=s_dt,
                    end_dt=e_dt,
                    state_db=state_db,
                    advance_watermark=True,
                )
                results["punches"] = res_p
                pushed_total += int(res_p.get("insertedCount", 0))

            # 2. Shift templates (SCD2)
            if "dbo.CaLamViecNew" in changed_set:
                shifts = fetch_mita_shifts()
                res_s = sync_shifts_to_pg(pg_url, shifts)
                results["shifts"] = res_s

            # 3. Employees & payroll + approval rule flags (SCD2)
            if changed_set & {"dbo.NHANVIEN", "dbo.tbl_AttendancePayrollFinal", "dbo.tbl_attendanceSchedDailyApproved"}:
                res_ep = sync_employees_and_payroll(
                    pg_url=pg_url,
                    start_date=p_start,
                    end_date=p_end,
                    dry_run=False,
                )
                results["employeesAndPayroll"] = res_ep

            _save_fingerprints(pg_eng, curr_fp, changed_set)

            # Always emit a heartbeat so topbar badge reflects fresh probe even with 0 changes
            if "dbo.CheckInOut" not in changed_set:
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

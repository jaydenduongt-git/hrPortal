"""1-way read-only MITACOSQL dbo.CaLamViecNew -> PostgreSQL 18 single-table SCD2 hr."coreShiftTemplate" sync.

Guarantees:
  * Strictly READ-ONLY against MITACOSQL (zero writes ever).
  * Single-table SCD Type 2: closes changed version (validPeriod upper bound) and inserts versionNo + 1.
  * Unchanged rows (matching SHA-256 rowHash) create ZERO new versions (100% idempotent).
  * Tracks every run inside hr."coreMitaSyncRun" and marks absent rows MISSING_IN_SOURCE (never deletes!).
"""

from __future__ import annotations

import datetime
import hashlib
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from ingest.mitaco.reader import load_mita_engine  # noqa: E402


def normalize_shift_key(code: str) -> str:
    return code.strip().upper().replace("Đ", "D")


def compute_duration_min(start_t: datetime.time, end_t: datetime.time) -> int:
    start_m = start_t.hour * 60 + start_t.minute
    end_m = end_t.hour * 60 + end_t.minute
    if end_m <= start_m:
        end_m += 1440
    return end_m - start_m


def compute_shift_row_hash(code: str, start_t: datetime.time, dur: int, expected: int, is_night: bool) -> str:
    raw = f"{code}|{start_t.isoformat()}|{dur}|{expected}|{str(is_night).lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _to_time(val: Any) -> datetime.time | None:
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        return val.time().replace(microsecond=0)
    if isinstance(val, datetime.time):
        return val.replace(microsecond=0)
    s = str(val).strip()
    if not s:
        return None
    parts = s.split(":")
    if len(parts) < 2:
        return None
    return datetime.time(int(parts[0]), int(parts[1]), int(parts[2].split(".")[0]) if len(parts) >= 3 else 0)


def fetch_mita_shifts() -> list[dict[str, Any]]:
    """Read raw shift start/end times ONLY from dbo.CaLamViecNew (expectedPunches is PG-owned since 013)."""
    sql = text(
        """
        SELECT
            LTRIM(RTRIM(c.CaLamViec)) AS shiftCode,
            CAST(c.GioVaoLamViec AS TIME) AS startTime,
            CAST(c.GioKetThucLamViec AS TIME) AS endTime
        FROM dbo.CaLamViecNew c
        WHERE c.CaLamViec IS NOT NULL
          AND LTRIM(RTRIM(c.CaLamViec)) <> N''
        ORDER BY shiftCode ASC
        """
    )
    engine = load_mita_engine()
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(sql).mappings().all()]


def sync_shifts_to_pg(pg_url: str, mita_rows: list[dict[str, Any]]) -> dict[str, int]:
    pg_engine = create_engine(pg_url, future=True)
    try:
        return _sync_shifts_to_pg_inner(pg_engine, mita_rows)
    finally:
        pg_engine.dispose()


def _sync_shifts_to_pg_inner(pg_engine: Any, mita_rows: list[dict[str, Any]]) -> dict[str, int]:
    inserted = 0
    updated = 0
    skipped = 0
    seen_keys: set[str] = set()

    with pg_engine.begin() as conn:
        run_id = int(
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreMitaSyncRun" ("sourceTable", "sourceRowCount", "statusCode")
                    VALUES ('dbo.CaLamViecNew', :cnt, 'RUNNING')
                    RETURNING "syncRunId"
                    """
                ),
                {"cnt": len(mita_rows)},
            ).scalar_one()
        )

        cur_rows = conn.execute(
            text(
                """
                SELECT "templateId", "shiftCode", "versionNo", "rowHash", "changeType",
                       "validPeriod", "expectedPunches", "ruleOwner"
                FROM hr."coreShiftTemplate"
                WHERE upper_inf("validPeriod")
                """
            )
        ).mappings().all()
        cur_by_code = {str(r["shiftCode"]): dict(r) for r in cur_rows}

        now_ts = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
        today_vn = conn.execute(text("SELECT (clock_timestamp() AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE")).scalar_one()
        locked_months = {
            r[0]
            for r in conn.execute(
                text(
                    'SELECT "periodMonth" FROM hr."corePayrollPeriod" '
                    "WHERE \"periodStatus\" IN ('LOCKED', 'VERIFIED')"
                )
            ).fetchall()
        }
        for r in mita_rows:
            code = str(r["shiftCode"]).strip()
            norm = normalize_shift_key(code)
            if not code or norm in seen_keys or code.upper().startswith("DEMO"):
                skipped += 1
                continue
            start_t = _to_time(r.get("startTime"))
            end_t = _to_time(r.get("endTime"))
            if start_t is None or end_t is None:
                skipped += 1
                continue
            dur = compute_duration_min(start_t, end_t)
            if dur <= 0 or dur > 960:
                skipped += 1
                continue
            existing = cur_by_code.get(code)
            # Slice 2A: Never overwrite PG_NATIVE shift rules; preserve PG expectedPunches for existing shifts
            if existing is not None and str(existing.get("ruleOwner") or "") == "PG_NATIVE":
                seen_keys.add(norm)
                skipped += 1
                continue
            is_night = start_t.hour >= 20 or start_t.hour < 6 or (start_t.hour * 60 + start_t.minute + dur) > 1320
            expected = int(existing["expectedPunches"]) if existing is not None else int(r.get("expectedPunches") or 2)
            if expected not in (2, 4):
                expected = 2
            row_hash = compute_shift_row_hash(code, start_t, dur, expected, is_night)
            seen_keys.add(norm)
            if existing is None:
                conn.execute(
                    text(
                        """
                        INSERT INTO hr."coreShiftTemplate" (
                            "shiftCode", "startLocal", "durationMin", "expectedPunches",
                            "isNightEligible", "effectiveFrom", "effectivePeriod", "effectiveStatus", "isCurrent",
                            "versionNo", "rowHash", "changeType", "validPeriod", "syncRunId"
                        ) VALUES (
                            :shiftCode, :startLocal, :durationMin, :expectedPunches,
                            :isNightEligible, DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE', TRUE,
                            1, :rowHash, 'INSERT', tstzrange(:now_ts, NULL, '[)'), :syncRunId
                        )
                        """
                    ),
                    {
                        "shiftCode": code,
                        "startLocal": start_t,
                        "durationMin": dur,
                        "expectedPunches": expected,
                        "isNightEligible": is_night,
                        "rowHash": row_hash,
                        "now_ts": now_ts,
                        "syncRunId": run_id,
                    },
                )
                inserted += 1
            elif str(existing["rowHash"] or "").strip() != row_hash:
                # Auto-activate on VN today when safe (open month, no payroll rows >= today, strictly after prev start).
                # Otherwise queue PENDING_EFFECTIVE_DATE so HR/Founder confirms the exact business effective date.
                has_impacted_payroll = bool(
                    conn.execute(
                        text(
                            """
                            SELECT EXISTS (
                                SELECT 1 FROM hr."corePayrollFinal" p
                                WHERE p."isCurrent" = TRUE
                                  AND REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D') = :norm
                                  AND p."attendanceDate" >= :today_vn
                            )
                            """
                        ),
                        {"norm": norm, "today_vn": today_vn},
                    ).scalar_one()
                )
                prev_active = conn.execute(
                    text(
                        """
                        SELECT "templateId", lower("effectivePeriod") AS eff_start
                        FROM hr."coreShiftTemplate"
                        WHERE "shiftCode" = :code AND "effectiveStatus" = 'ACTIVE' AND "effectivePeriod" IS NOT NULL
                        ORDER BY "versionNo" DESC
                        LIMIT 1
                        """
                    ),
                    {"code": code},
                ).mappings().first()
                can_auto_activate = (
                    not has_impacted_payroll
                    and today_vn.replace(day=1) not in locked_months
                    and (prev_active is None or today_vn > prev_active["eff_start"])
                )

                if can_auto_activate and prev_active is not None:
                    conn.execute(
                        text(
                            """
                            UPDATE hr."coreShiftTemplate"
                            SET "effectiveTo" = :today_vn,
                                "effectivePeriod" = daterange(lower("effectivePeriod"), :today_vn, '[)')
                            WHERE "templateId" = :prev_tid
                            """
                        ),
                        {"today_vn": today_vn, "prev_tid": prev_active["templateId"]},
                    )

                conn.execute(
                    text(
                        """
                        UPDATE hr."coreShiftTemplate"
                        SET "validPeriod" = tstzrange(lower("validPeriod"), GREATEST(:now_ts, lower("validPeriod") + INTERVAL '1 microsecond'), '[)'),
                            "isCurrent" = FALSE
                        WHERE "templateId" = :tid
                        """
                    ),
                    {"now_ts": now_ts, "tid": existing["templateId"]},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO hr."coreShiftTemplate" (
                            "shiftCode", "startLocal", "durationMin", "expectedPunches",
                            "isNightEligible", "effectiveFrom", "effectivePeriod", "effectiveStatus", "isCurrent",
                            "versionNo", "rowHash", "changeType", "validPeriod", "syncRunId"
                        ) VALUES (
                            :shiftCode, :startLocal, :durationMin, :expectedPunches,
                            :isNightEligible, :today_vn,
                            CASE WHEN :auto_act THEN daterange(:today_vn, NULL, '[)') ELSE NULL END,
                            CASE WHEN :auto_act THEN 'ACTIVE' ELSE 'PENDING_EFFECTIVE_DATE' END,
                            TRUE,
                            :ver, :rowHash, :ctype,
                            tstzrange(GREATEST(:now_ts, :prev_low + INTERVAL '1 microsecond'), NULL, '[)'), :syncRunId
                        )
                        """
                    ),
                    {
                        "shiftCode": code,
                        "startLocal": start_t,
                        "durationMin": dur,
                        "expectedPunches": expected,
                        "isNightEligible": is_night,
                        "today_vn": today_vn,
                        "auto_act": can_auto_activate,
                        "ver": int(existing["versionNo"]) + 1,
                        "rowHash": row_hash,
                        "ctype": "RESTORED" if existing["changeType"] == "MISSING_IN_SOURCE" else "UPDATE",
                        "now_ts": now_ts,
                        "prev_low": existing["validPeriod"].lower,
                        "syncRunId": run_id,
                    },
                )
                updated += 1

        # Mark non-DEMO, non-PG_NATIVE shifts absent from complete CaLamViecNew fetch as MISSING_IN_SOURCE (never DELETE!)
        missing = 0
        for code, existing in cur_by_code.items():
            if code.upper().startswith("DEMO") or normalize_shift_key(code) in seen_keys:
                continue
            if str(existing.get("ruleOwner") or "") == "PG_NATIVE":
                continue
            if existing["changeType"] == "MISSING_IN_SOURCE":
                continue
            old_full = conn.execute(
                text('SELECT * FROM hr."coreShiftTemplate" WHERE "templateId" = :tid'),
                {"tid": existing["templateId"]},
            ).mappings().one()
            conn.execute(
                text(
                    """
                    UPDATE hr."coreShiftTemplate"
                    SET "validPeriod" = tstzrange(lower("validPeriod"), GREATEST(:now_ts, lower("validPeriod") + INTERVAL '1 microsecond'), '[)'),
                        "isCurrent" = FALSE
                    WHERE "templateId" = :tid
                    """
                ),
                {"now_ts": now_ts, "tid": existing["templateId"]},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreShiftTemplate" (
                        "shiftCode", "startLocal", "durationMin", "expectedPunches",
                        "isNightEligible", "effectiveFrom", "isCurrent",
                        "versionNo", "rowHash", "changeType", "validPeriod", "syncRunId"
                    ) VALUES (
                        :shiftCode, :startLocal, :durationMin, :expectedPunches,
                        :isNightEligible, CURRENT_DATE, TRUE,
                        :ver, :rowHash, 'MISSING_IN_SOURCE',
                        tstzrange(GREATEST(:now_ts, :prev_low + INTERVAL '1 microsecond'), NULL, '[)'), :syncRunId
                    )
                    """
                ),
                {
                    "shiftCode": str(old_full["shiftCode"]),
                    "startLocal": old_full["startLocal"],
                    "durationMin": int(old_full["durationMin"]),
                    "expectedPunches": int(old_full["expectedPunches"]),
                    "isNightEligible": bool(old_full["isNightEligible"]),
                    "ver": int(old_full["versionNo"]) + 1,
                    "rowHash": hashlib.sha256((str(old_full["rowHash"]).strip() + "|MISSING").encode("utf-8")).hexdigest(),
                    "now_ts": now_ts,
                    "prev_low": old_full["validPeriod"].lower,
                    "syncRunId": run_id,
                },
            )
            missing += 1

        conn.execute(
            text(
                """
                UPDATE hr."coreMitaSyncRun"
                SET "insertedCount" = :ins, "updatedCount" = :upd, "missingCount" = :mis,
                    "statusCode" = 'OK', "finishedDate" = clock_timestamp()
                WHERE "syncRunId" = :rid
                """
            ),
            {"ins": inserted, "upd": updated, "mis": missing, "rid": run_id},
        )
        total = int(conn.execute(text('SELECT COUNT(*) FROM hr."vwShiftTemplateCurrent"')).scalar_one())

    return {"syncRunId": run_id, "source": len(mita_rows), "inserted": inserted, "updated": updated, "missing": missing, "skipped": skipped, "pg_current": total}


def main() -> int:
    pg_url = os.environ.get("PG_ADMIN_URL", "postgresql+psycopg2://127.0.0.1:5436/pmk_hr_local")
    rows = fetch_mita_shifts()
    summary = sync_shifts_to_pg(pg_url, rows)
    print(f"syncShiftTemplates SCD2 done: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

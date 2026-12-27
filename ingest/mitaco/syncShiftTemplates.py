"""1-way read-only MITACOSQL dbo.CaLamViecNew -> PostgreSQL 18 hr."coreShiftTemplate" sync.

Guarantees:
  * Strictly READ-ONLY against MITACOSQL (zero writes ever).
  * Handles overnight shifts (endLocal <= startLocal -> duration wraps +24h).
  * Normalizes Vietnamese Đ -> D on lookup keys matching syncDailyReviewGsheet.py.
  * Idempotent upsert preserving existing DEMO rows untouched.
"""

from __future__ import annotations

import datetime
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
    sql = text(
        """
        SELECT
            LTRIM(RTRIM(CaLamViec)) AS shiftCode,
            CAST(GioVaoLamViec AS TIME) AS startTime,
            CAST(GioKetThucLamViec AS TIME) AS endTime
        FROM dbo.CaLamViecNew
        WHERE CaLamViec IS NOT NULL
          AND LTRIM(RTRIM(CaLamViec)) <> N''
        ORDER BY shiftCode ASC
        """
    )
    engine = load_mita_engine()
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(sql).mappings().all()]
    return rows


def sync_shifts_to_pg(pg_url: str, mita_rows: list[dict[str, Any]]) -> dict[str, int]:
    pg_engine = create_engine(pg_url, future=True)
    upserted = 0
    skipped = 0
    seen_keys: set[str] = set()

    upsert_sql = text(
        """
        INSERT INTO hr."coreShiftTemplate" (
            "shiftCode", "startLocal", "durationMin", "expectedPunches",
            "isNightEligible", "effectiveFrom", "isCurrent"
        )
        VALUES (
            :shiftCode, :startLocal, :durationMin, :expectedPunches,
            :isNightEligible, CURRENT_DATE, TRUE
        )
        ON CONFLICT ("shiftCode") DO UPDATE SET
            "startLocal"      = EXCLUDED."startLocal",
            "durationMin"     = EXCLUDED."durationMin",
            "isNightEligible" = EXCLUDED."isNightEligible",
            "isCurrent"       = TRUE
        WHERE (
            hr."coreShiftTemplate"."startLocal",
            hr."coreShiftTemplate"."durationMin",
            hr."coreShiftTemplate"."isNightEligible"
        ) IS DISTINCT FROM (
            EXCLUDED."startLocal",
            EXCLUDED."durationMin",
            EXCLUDED."isNightEligible"
        )
        """
    )

    with pg_engine.begin() as conn:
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
            is_night = start_t.hour >= 20 or start_t.hour < 6 or (start_t.hour * 60 + start_t.minute + dur) > 1320
            conn.execute(
                upsert_sql,
                {
                    "shiftCode": code,
                    "startLocal": start_t,
                    "durationMin": dur,
                    "expectedPunches": 2,
                    "isNightEligible": is_night,
                },
            )
            seen_keys.add(norm)
            upserted += 1

        total = int(conn.execute(text('SELECT COUNT(*) FROM hr."coreShiftTemplate"')).scalar_one())
        missing = [
            str(x)
            for x in conn.execute(
                text(
                    """
                    SELECT DISTINCT p."shiftCode"
                    FROM hr."corePayrollFinal" p
                    LEFT JOIN hr."coreShiftTemplate" t
                      ON REPLACE(UPPER(BTRIM(p."shiftCode")), 'Đ', 'D')
                       = REPLACE(UPPER(BTRIM(t."shiftCode")), 'Đ', 'D')
                    WHERE t."shiftCode" IS NULL
                    ORDER BY 1
                    """
                )
            ).scalars().all()
        ]

    return {"source": len(mita_rows), "processed": upserted, "skipped": skipped, "pg_total": total, "missing_count": len(missing)}


def main() -> int:
    pg_url = os.environ.get(
        "PG_ADMIN_URL",
        "postgresql+psycopg2://127.0.0.1:5436/pmk_hr_local",
    )
    rows = fetch_mita_shifts()
    summary = sync_shifts_to_pg(pg_url, rows)
    print(f"syncShiftTemplates done: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Idempotent zero-PII sync of Google Sheet alias tab (gid=213127040) into hr."coreEmployeeAlias".

Usage:
  python ingest/schedule/syncAliasSheet.py --csv /path/to/sheet_aliases.csv --pg-url postgresql://...
  python ingest/schedule/syncAliasSheet.py --csv /path/to/sheet_aliases.csv --pg-url postgresql://... --apply

Per Founder approval:
  - Keeps ALL rows (for rows missing employeeNickName, falls back to employeeName/displayName).
  - Never prints PII rows to stdout (counts only).
  - Strictly idempotent: 2nd --apply run produces 0 changes.
  - Unknown employeeNum rows are quarantined into hr."coreAliasReviewQueue" instead of guessed.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import re
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text


def _clean(val: str | None) -> str:
    return re.sub(r"\s+", " ", (val or "").strip())


def _read_rows(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        out: list[dict[str, str]] = []
        for raw in reader:
            emp_code = _clean(raw.get("employeeNum")).upper()
            emp_name = _clean(raw.get("employeeName"))
            nick = _clean(raw.get("employeeNickName"))
            dept = _clean(raw.get("Bộ Phân") or raw.get("Bộ Phận"))
            if not (emp_code or emp_name or nick):
                continue
            out.append(
                {
                    "employeeCode": emp_code,
                    "employeeName": emp_name,
                    "nickName": nick,
                    "deptName": dept,
                }
            )
    return out


def sync_alias_sheet(
    pg_url: str,
    csv_path: Path,
    *,
    apply: bool = False,
    effective_from: datetime.date = datetime.date(2026, 1, 1),
) -> dict[str, int]:
    rows = _read_rows(csv_path)
    stats: dict[str, int] = {
        "sheet_rows": len(rows),
        "missing_nick_fallback": 0,
        "unknown_employee": 0,
        "already_present": 0,
        "inserted_alias": 0,
        "preferred_set": 0,
        "quarantined_queue": 0,
    }

    engine = create_engine(pg_url, future=True)
    with engine.begin() as conn:
        emp_map = {
            r["employeeCode"]: (r["employeeId"], r["displayName"])
            for r in conn.execute(
                text('SELECT "employeeId", "employeeCode", "displayName" FROM hr."vwEmployeeCurrent"')
            ).mappings()
        }

        for row in rows:
            code = row["employeeCode"]
            if code not in emp_map:
                stats["unknown_employee"] += 1
                if apply and row["nickName"]:
                    exists_q = conn.execute(
                        text(
                            """
                            SELECT 1 FROM hr."coreAliasReviewQueue"
                            WHERE "aliasKey" = hr."fnAliasKey"(:raw)
                              AND "statusCode" = 'OPEN'
                            LIMIT 1
                            """
                        ),
                        {"raw": row["nickName"]},
                    ).first()
                    if not exists_q:
                        conn.execute(
                            text(
                                """
                                INSERT INTO hr."coreAliasReviewQueue" ("sourceRef", "aliasRaw", "reasonCode", "statusCode")
                                VALUES ('SHEET_GID_213127040', :raw, 'UNKNOWN', 'OPEN')
                                """
                            ),
                            {"raw": row["nickName"]},
                        )
                        stats["quarantined_queue"] += 1
                continue

            emp_id, display_name = emp_map[code]
            alias_raw = row["nickName"]
            if not alias_raw:
                alias_raw = row["employeeName"] or display_name
                stats["missing_nick_fallback"] += 1
            if not alias_raw:
                continue

            existing = conn.execute(
                text(
                    """
                    SELECT "aliasId", "employeeId", "isPreferredDisplay"
                    FROM hr."coreEmployeeAlias"
                    WHERE "aliasKey" = hr."fnAliasKey"(:raw)
                      AND "branchScopeKey" = 0
                      AND upper_inf("effectivePeriod")
                    LIMIT 1
                    """
                ),
                {"raw": alias_raw},
            ).mappings().first()

            if existing:
                stats["already_present"] += 1
                if apply and existing["employeeId"] == emp_id:
                    full_vi = (row["employeeName"] or "").strip()
                    if full_vi:
                        conn.execute(
                            text(
                                """
                                UPDATE hr."coreEmployeeAlias"
                                SET "fullNameVi" = :full_vi
                                WHERE "employeeId" = :eid
                                  AND "branchId" IS NULL
                                  AND upper_inf("effectivePeriod")
                                  AND COALESCE("fullNameVi", '') <> :full_vi
                                """
                            ),
                            {"eid": emp_id, "full_vi": full_vi},
                        )
                if apply and existing["employeeId"] == emp_id and not existing["isPreferredDisplay"]:
                    # Check if employee already has another active preferred display alias
                    has_pref = conn.execute(
                        text(
                            """
                            SELECT 1 FROM hr."coreEmployeeAlias"
                            WHERE "employeeId" = :eid
                              AND "isPreferredDisplay" = TRUE
                              AND upper_inf("effectivePeriod")
                            LIMIT 1
                            """
                        ),
                        {"eid": emp_id},
                    ).first()
                    if not has_pref:
                        conn.execute(
                            text(
                                """
                                UPDATE hr."coreEmployeeAlias"
                                SET "isPreferredDisplay" = TRUE,
                                    "confirmedBy" = 'syncAliasSheet.py',
                                    "confirmedDate" = clock_timestamp()
                                WHERE "aliasId" = :aid
                                """
                            ),
                            {"aid": existing["aliasId"]},
                        )
                        stats["preferred_set"] += 1
                continue

            if apply:
                has_pref = conn.execute(
                    text(
                        """
                        SELECT 1 FROM hr."coreEmployeeAlias"
                        WHERE "employeeId" = :eid
                          AND "isPreferredDisplay" = TRUE
                          AND upper_inf("effectivePeriod")
                        LIMIT 1
                        """
                    ),
                    {"eid": emp_id},
                ).first()
                make_pref = has_pref is None
                conn.execute(
                    text(
                        """
                        INSERT INTO hr."coreEmployeeAlias" (
                            "employeeId", "branchId", "aliasRaw", "effectivePeriod",
                            "aliasSource", "isPreferredDisplay", "confirmedBy", "confirmedDate"
                        )
                        VALUES (
                            :eid, NULL, :raw, daterange(:eff, NULL, '[)'),
                            'SHEET_SEED', :pref, 'syncAliasSheet.py', clock_timestamp()
                        )
                        """
                    ),
                    {
                        "eid": emp_id,
                        "raw": alias_raw,
                        "eff": effective_from,
                        "pref": make_pref,
                    },
                )
                if make_pref:
                    stats["preferred_set"] += 1
            stats["inserted_alias"] += 1

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync alias Google Sheet CSV into PostgreSQL (zero PII output).")
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--pg-url", required=True)
    parser.add_argument("--apply", action="store_true", help="Write changes to PG (default is dry-run).")
    args = parser.parse_args()
    result: dict[str, Any] = sync_alias_sheet(args.pg_url, args.csv, apply=args.apply)
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode}] {result}")


if __name__ == "__main__":
    main()

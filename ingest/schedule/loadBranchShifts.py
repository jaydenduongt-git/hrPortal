#!/usr/bin/env python3
"""Zero-PII idempotent loader: 'Ca Lam Viec' Excel sheet -> hr.\"coreBranchShift\"."""
from __future__ import annotations

import argparse
import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import os
from pathlib import Path

import openpyxl
from sqlalchemy import create_engine, text


def _parse_time(val: object) -> datetime.time | None:
    if val is None:
        return None
    if isinstance(val, datetime.time):
        return val.replace(second=0, microsecond=0)
    if isinstance(val, datetime.datetime):
        return val.time().replace(second=0, microsecond=0)
    s = str(val).strip()
    if not s:
        return None
    parts = s.split(":")
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return datetime.time(int(parts[0]), int(parts[1]))
    return None


def _parse_decimal(val: object) -> Decimal | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _parse_int(val: object) -> int | None:
    d = _parse_decimal(val)
    return int(d) if d is not None else None


def load_branch_shifts(xlsx_path: Path, pg_url: str, tab_name: str = "Ca Lam Viec") -> dict[str, int]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    if tab_name not in wb.sheetnames:
        raise SystemExit(f"Tab '{tab_name}' not found in {xlsx_path.name}. Found: {wb.sheetnames}")
    ws = wb[tab_name]

    rows: list[dict[str, object]] = []
    for r in range(3, ws.max_row + 1):
        dept = str(ws.cell(r, 1).value or "").strip() or None
        pos = str(ws.cell(r, 2).value or "").strip() or None
        branch_code = str(ws.cell(r, 3).value or "").strip().upper()
        shift_label = str(ws.cell(r, 4).value or "").strip() or None
        meaning = str(ws.cell(r, 5).value or "").strip() or None
        shift_code = str(ws.cell(r, 6).value or "").strip()
        start_local = _parse_time(ws.cell(r, 7).value)
        end_local = _parse_time(ws.cell(r, 8).value)
        punches = _parse_int(ws.cell(r, 9).value)
        break_min = _parse_decimal(ws.cell(r, 10).value)
        paid_hours = _parse_decimal(ws.cell(r, 11).value)
        if not branch_code or not shift_code:
            continue
        sched_group = "BAN_HANG" if any(tok in shift_code.upper() for tok in ("_XLDH_", "_TN_")) else "KHO_HANG"
        payload = f"{branch_code}|{shift_code}|{sched_group}|{dept}|{pos}|{shift_label}|{meaning}|{start_local}|{end_local}|{punches}|{break_min}|{paid_hours}"
        row_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        rows.append(
            {
                "branchCode": branch_code,
                "shiftCode": shift_code,
                "scheduleGroup": sched_group,
                "deptName": dept,
                "positionCode": pos,
                "shiftLabel": shift_label,
                "meaningNote": meaning,
                "startLocal": start_local,
                "endLocal": end_local,
                "expectedPunches": punches,
                "breakMin": break_min,
                "paidHours": paid_hours,
                "rowHash": row_hash,
            }
        )

    engine = create_engine(pg_url, future=True)
    inserted = updated = unchanged = 0
    with engine.begin() as conn:
        branch_map = {
            str(r[0]).upper(): int(r[1])
            for r in conn.execute(text('SELECT "branchCode", "branchId" FROM hr."coreBranch"')).fetchall()
        }
        for item in rows:
            bc = str(item["branchCode"])
            if bc not in branch_map:
                raise SystemExit(f"Unknown branchCode '{bc}' in sheet row for {item['shiftCode']}")
            bid = branch_map[bc]
            skey = str(conn.execute(text('SELECT hr."fnShiftKey"(:sc)'), {"sc": item["shiftCode"]}).scalar_one())
            cur = conn.execute(
                text(
                    'SELECT "branchShiftId", "rowHash" FROM hr."coreBranchShift" '
                    'WHERE "shiftKey" = :sk AND upper_inf("validPeriod") LIMIT 1'
                ),
                {"sk": skey},
            ).mappings().first()
            if cur:
                if str(cur["rowHash"]).strip() == str(item["rowHash"]):
                    unchanged += 1
                    continue
                conn.execute(
                    text(
                        'UPDATE hr."coreBranchShift" '
                        'SET "validPeriod" = tstzrange(lower("validPeriod"), now(), \'[)\') '
                        'WHERE "branchShiftId" = :id'
                    ),
                    {"id": int(cur["branchShiftId"])},
                )
                updated += 1
            else:
                inserted += 1
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreBranchShift" (
                        "branchId", "shiftCode", "scheduleGroup", "deptName", "positionCode",
                        "shiftLabel", "meaningNote", "startLocal", "endLocal",
                        "expectedPunches", "breakMin", "paidHours", "rowHash"
                    ) VALUES (
                        :bid, :shiftCode, :scheduleGroup, :deptName, :positionCode,
                        :shiftLabel, :meaningNote, :startLocal, :endLocal,
                        :expectedPunches, :breakMin, :paidHours, :rowHash
                    )
                    """
                ),
                {**item, "bid": bid},
            )
    return {"total": len(rows), "inserted": inserted, "updated": updated, "unchanged": unchanged}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True, type=Path)
    ap.add_argument("--pg-url", default=os.environ.get("PG_URL", ""))
    args = ap.parse_args()
    if not args.pg_url:
        raise SystemExit("Provide --pg-url or set PG_URL.")
    stats = load_branch_shifts(args.xlsx, args.pg_url)
    print(f"Loaded coreBranchShift: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

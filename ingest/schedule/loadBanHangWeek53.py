#!/usr/bin/env python3
"""Zero-PII idempotent insert-only loader: Bán Hàng Week 53 (2026-12-28..2027-01-03) -> PostgreSQL 18.

Reads tab 'Lich' (cols BP..BY, Tuần 53) from the Bán Hàng workbook (kept outside Git).
- Insert-only: NEVER deletes or touches existing Kho Hàng assignments.
- Fail-closed unless all 4 branches (CN1..CN4) have an existing DRAFT version for 2026-12-28.
- Cross-branch Saturday cover cells (CN1 -> CN3/CN4) are stored in the destination branch's
  version with origin='COVER' and workBranchId=destination branch, preserving employee identity.
- Exact reruns skip already-present rows and insert 0 duplicates.
"""
from __future__ import annotations

import argparse
import datetime
import os
from pathlib import Path
import unicodedata
from zoneinfo import ZoneInfo

import openpyxl
from sqlalchemy import create_engine, text

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
WEEK_START = datetime.date(2026, 12, 28)


def _norm(s: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(s or "")).strip().upper().split())


def _parse_week53_cells(xlsx_path: Path) -> list[tuple[str, str, datetime.date, str]]:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    if "Lich" not in wb.sheetnames:
        raise SystemExit(f"Tab 'Lich' not found in {xlsx_path.name}. Found: {wb.sheetnames}")
    ws = wb["Lich"]
    rows = list(ws.iter_rows(min_row=1, max_row=40, values_only=True))
    wb.close()

    # Locate 'Tuần 53' header column dynamically (col BP = 0-based 67)
    w53_col: int | None = None
    for r_i in (0, 2):
        for c_i, v in enumerate(rows[r_i]):
            if v is not None and str(v).strip() in ("53", "53.0", "Tuần 53"):
                w53_col = c_i
                break
        if w53_col is not None:
            break
    if w53_col is None:
        raise SystemExit("Could not locate 'Tuần 53' header in tab 'Lich'.")

    shift_col = w53_col + 1
    first_day_col = w53_col + 3
    if not rows[1][first_day_col]:
        raise SystemExit(f"Missing Week 53 Monday date at col {first_day_col + 1}.")

    cells: list[tuple[str, str, datetime.date, str]] = []
    for r_i in range(3, len(rows)):
        row = rows[r_i]
        sc_raw = row[shift_col] if len(row) > shift_col else None
        if not sc_raw or not str(sc_raw).strip():
            continue
        shift_code = str(sc_raw).strip()
        if not any(tok in shift_code.upper() for tok in ("_XLDH_", "_TN_")):
            continue
        branch_code = shift_code.split("_", 1)[0].upper()
        for d_i in range(7):
            val = row[first_day_col + d_i] if len(row) > first_day_col + d_i else None
            if val is None or not str(val).strip():
                continue
            wdate = WEEK_START + datetime.timedelta(days=d_i)
            cells.append((branch_code, shift_code, wdate, str(val).strip()))
    return cells


def load_ban_hang_week53(xlsx_path: Path, pg_url: str, *, dry_run: bool = False) -> dict[str, int]:
    cells = _parse_week53_cells(xlsx_path)
    if not cells:
        raise SystemExit("No Bán Hàng Week 53 cells parsed.")

    engine = create_engine(pg_url, future=True)
    inserted = skipped_existing = covers = 0

    with engine.begin() as conn:
        branches = {
            str(r[0]).upper(): int(r[1])
            for r in conn.execute(text('SELECT "branchCode", "branchId" FROM hr."coreBranch"')).fetchall()
        }
        versions: dict[str, int] = {}
        for bc in ("CN1", "CN2", "CN3", "CN4"):
            if bc not in branches:
                raise SystemExit(f"Missing branch '{bc}' in hr.\"coreBranch\".")
            vrow = conn.execute(
                text(
                    'SELECT "versionId", "status" FROM hr."coreSchedVersion" '
                    'WHERE "branchId" = :bid AND "periodStart" = :ps '
                    'ORDER BY "versionId" DESC LIMIT 1'
                ),
                {"bid": branches[bc], "ps": WEEK_START},
            ).mappings().first()
            if not vrow:
                raise SystemExit(f"Missing Week 53 ({WEEK_START}) DRAFT version for {bc}.")
            if str(vrow["status"]) != "DRAFT":
                raise SystemExit(
                    f"Refusing to load Bán Hàng into {bc} versionId={vrow['versionId']} with status={vrow['status']} (must be DRAFT)."
                )
            versions[bc] = int(vrow["versionId"])

        tpl_rows = conn.execute(
            text(
                """
                SELECT hr."fnShiftKey"(t."shiftCode"::text) AS sk, t."templateId", t."startLocal", t."durationMin"
                FROM hr."coreShiftTemplate" t
                WHERE t."effectiveStatus" = 'ACTIVE' AND upper_inf(t."validPeriod")
                ORDER BY t."versionNo" ASC
                """
            )
        ).mappings().all()
        tpl_by_key = {str(r["sk"]): dict(r) for r in tpl_rows}

        for bc, shift_code, wdate, nick_raw in cells:
            skey = str(conn.execute(text('SELECT hr."fnShiftKey"(:sc)'), {"sc": shift_code}).scalar_one())
            tpl = tpl_by_key.get(skey)
            if not tpl:
                raise SystemExit(f"Active shiftTemplate missing for '{shift_code}' (key={skey}).")
            tid = int(tpl["templateId"])
            vid = versions[bc]
            bid = branches[bc]

            # Resolve employee strictly via hr."vwEmployeeAliases" (fail closed on 0 or >1)
            norm_nick = _norm(nick_raw)
            eids = conn.execute(
                text(
                    'SELECT DISTINCT "employeeId", "branchCode" FROM hr."vwEmployeeAliases" '
                    'WHERE upper(btrim("aliasRaw")) = :k'
                ),
                {"k": norm_nick},
            ).fetchall()
            if not eids:
                norm_nodot = " ".join(norm_nick.replace(".", " ").split())
                eids = conn.execute(
                    text(
                        'SELECT DISTINCT "employeeId", "branchCode" FROM hr."vwEmployeeAliases" '
                        'WHERE upper(btrim(replace("aliasRaw", \'.\', \' \'))) = :k'
                    ),
                    {"k": norm_nodot},
                ).fetchall()
            if len(eids) != 1:
                raise SystemExit(f"Alias lookup failed for {bc} {wdate} {shift_code} (matches={len(eids)}).")
            emp_id = int(eids[0][0])

            # Determine home branch from employee's primary shift count in Week 53 Bán Hàng
            # (or CN1 if appearing in CN1 shift list as Saturday cross-branch cover)
            home_branch = bc
            if wdate.isoweekday() == 6 and bc in ("CN3", "CN4"):
                in_cn1 = any(c_bc == "CN1" and _norm(c_nick) == norm_nick for c_bc, _, _, c_nick in cells)
                if in_cn1:
                    home_branch = "CN1"

            origin = "COVER" if home_branch != bc else "ROTATION"
            if origin == "COVER":
                covers += 1

            # Idempotency check: skip exact existing row
            exists = conn.execute(
                text(
                    'SELECT 1 FROM hr."coreShiftAssignment" '
                    'WHERE "versionId" = :vid AND "employeeId" = :eid '
                    '  AND "attendanceDate" = :dt AND "templateId" = :tid'
                ),
                {"vid": vid, "eid": emp_id, "dt": wdate, "tid": tid},
            ).fetchone()
            if exists:
                skipped_existing += 1
                continue

            # Build Vietnam-timezone tstzrange period
            start_t: datetime.time = tpl["startLocal"]
            dur_min = int(tpl["durationMin"])
            start_dt = datetime.datetime.combine(wdate, start_t, tzinfo=VN_TZ)
            end_dt = start_dt + datetime.timedelta(minutes=dur_min)

            # Cross-version overlap guard (exCoreShiftNoOverlap only enforces within 1 version)
            overlap = conn.execute(
                text(
                    """
                    SELECT 1
                    FROM hr."coreShiftAssignment" a
                    JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
                    WHERE a."employeeId" = :eid
                      AND v."status" IN ('DRAFT', 'PUBLISHED')
                      AND a."period" && tstzrange(:s, :e, '[)')
                    LIMIT 1
                    """
                ),
                {"eid": emp_id, "s": start_dt, "e": end_dt},
            ).fetchone()
            if overlap:
                raise SystemExit(f"Overlap detected for employeeId={emp_id} on {wdate} ({shift_code}).")

            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreShiftAssignment" (
                        "versionId", "employeeId", "templateId", "attendanceDate",
                        "period", "origin", "workBranchId"
                    ) VALUES (
                        :vid, :eid, :tid, :dt,
                        tstzrange(:s, :e, '[)'), :origin, :wbid
                    )
                    """
                ),
                {
                    "vid": vid,
                    "eid": emp_id,
                    "tid": tid,
                    "dt": wdate,
                    "s": start_dt,
                    "e": end_dt,
                    "origin": origin,
                    "wbid": bid,
                },
            )
            inserted += 1

        if dry_run:
            conn.rollback()

    return {
        "parsed": len(cells),
        "inserted": inserted,
        "skipped_existing": skipped_existing,
        "covers": covers,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True, type=Path)
    ap.add_argument("--pg-url", default=os.environ.get("PG_URL", ""))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not args.pg_url:
        raise SystemExit("Provide --pg-url or set PG_URL.")
    stats = load_ban_hang_week53(args.xlsx, args.pg_url, dry_run=args.dry_run)
    print(f"Bán Hàng Week 53 load ({'DRY RUN' if args.dry_run else 'COMMITTED'}): {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

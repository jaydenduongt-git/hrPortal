#!/usr/bin/env python3
"""Zero-PII idempotent seeder for Tuan_53.xlsx 'Nguyên Tắc' rotation patterns in PostgreSQL 18.

Reads slot holders directly from Week 53 (2026-12-28) assignments already in PG (no Excel PII in Git).
Populates:
  - hr."coreRotationSlot"
  - hr."coreSlotHolder"
  - hr."coreRotationPattern"
  - hr."coreStaffingRule"
"""
from __future__ import annotations

import argparse
import datetime
import os

from sqlalchemy import create_engine, text


def seed_rotation_rules(pg_url: str, anchor_monday: datetime.date = datetime.date(2026, 12, 28)) -> dict[str, int]:
    engine = create_engine(pg_url, future=True)
    eff_start = datetime.date(2026, 12, 1)
    slots_added = holders_added = pats_added = rules_added = 0

    with engine.begin() as conn:
        branches = {
            str(r[0]).upper(): int(r[1])
            for r in conn.execute(text('SELECT "branchCode", "branchId" FROM hr."coreBranch"')).fetchall()
        }
        # Map active shiftCode -> templateId (via fnShiftKey for CĐ/CD safety)
        tpl_rows = conn.execute(
            text(
                """
                SELECT hr."fnShiftKey"(t."shiftCode") AS sk, t."templateId"
                FROM hr."coreShiftTemplate" t
                WHERE t."effectiveStatus" = 'ACTIVE' AND upper_inf(t."validPeriod")
                ORDER BY t."versionNo" ASC
                """
            )
        ).fetchall()
        tpl_by_key = {str(r[0]): int(r[1]) for r in tpl_rows}

        def _tpl(shift_code: str) -> int | None:
            sk = str(conn.execute(text('SELECT hr."fnShiftKey"(:sc)'), {"sc": shift_code}).scalar_one())
            return tpl_by_key.get(sk)

        def _ensure_slot(branch_code: str, dept_code: str, slot_no: int, group_size: int) -> int:
            nonlocal slots_added
            bid = branches[branch_code]
            row = conn.execute(
                text(
                    'SELECT "slotId" FROM hr."coreRotationSlot" '
                    'WHERE "branchId" = :bid AND "deptCode" = :dc AND "slotNo" = :sn'
                ),
                {"bid": bid, "dc": dept_code, "sn": slot_no},
            ).fetchone()
            if row:
                return int(row[0])
            sid = int(
                conn.execute(
                    text(
                        """
                        INSERT INTO hr."coreRotationSlot" ("branchId", "deptCode", "slotNo", "groupSize", "isActive")
                        VALUES (:bid, :dc, :sn, :gs, TRUE)
                        RETURNING "slotId"
                        """
                    ),
                    {"bid": bid, "dc": dept_code, "sn": slot_no, "gs": group_size},
                ).scalar_one()
            )
            slots_added += 1
            return sid

        def _ensure_holder(slot_id: int, employee_id: int) -> None:
            nonlocal holders_added
            exists = conn.execute(
                text(
                    'SELECT 1 FROM hr."coreSlotHolder" '
                    'WHERE "slotId" = :sid AND "employeeId" = :eid AND upper_inf("effectivePeriod")'
                ),
                {"sid": slot_id, "eid": employee_id},
            ).fetchone()
            if exists:
                return
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreSlotHolder" ("slotId", "employeeId", "effectivePeriod")
                    VALUES (:sid, :eid, daterange(:ef, NULL, '[)'))
                    ON CONFLICT DO NOTHING
                    """
                ),
                {"sid": slot_id, "eid": employee_id, "ef": eff_start},
            )
            holders_added += 1

        def _ensure_pattern(
            pattern_code: str,
            branch_code: str,
            dept_code: str,
            group_size: int,
            cycle_weeks: int,
            cycle_week: int,
            iso_dow: int,
            slot_no: int,
            template_id: int | None,
        ) -> None:
            nonlocal pats_added
            bid = branches[branch_code]
            exists = conn.execute(
                text(
                    'SELECT 1 FROM hr."coreRotationPattern" '
                    'WHERE "patternCode" = :pc AND "cycleWeek" = :cw AND "isoDow" = :dow '
                    '  AND "slotNo" = :sn AND upper_inf("effectivePeriod")'
                ),
                {"pc": pattern_code, "cw": cycle_week, "dow": iso_dow, "sn": slot_no},
            ).fetchone()
            if exists:
                return
            conn.execute(
                text(
                    """
                    INSERT INTO hr."coreRotationPattern" (
                        "patternCode", "branchId", "deptCode", "groupSize",
                        "cycleWeeks", "cycleWeek", "isoDow", "slotNo", "templateId", "effectivePeriod"
                    ) VALUES (
                        :pc, :bid, :dc, :gs, :cws, :cw, :dow, :sn, :tid, daterange(:ef, NULL, '[)')
                    )
                    """
                ),
                {
                    "pc": pattern_code,
                    "bid": bid,
                    "dc": dept_code,
                    "gs": group_size,
                    "cws": cycle_weeks,
                    "cw": cycle_week,
                    "dow": iso_dow,
                    "sn": slot_no,
                    "tid": template_id,
                    "ef": eff_start,
                },
            )
            pats_added += 1

        def _week53_emp(branch_code: str, shift_code: str) -> int | None:
            row = conn.execute(
                text(
                    """
                    SELECT a."employeeId"
                    FROM hr."coreShiftAssignment" a
                    JOIN hr."coreSchedVersion" v ON v."versionId" = a."versionId"
                    JOIN hr."coreBranch" b ON b."branchId" = v."branchId"
                    JOIN hr."coreShiftTemplate" t ON t."templateId" = a."templateId"
                    WHERE b."branchCode" = :bc
                      AND v."periodStart" = :am
                      AND hr."fnShiftKey"(t."shiftCode") = hr."fnShiftKey"(:sc)
                      AND NOT EXISTS (
                          SELECT 1 FROM hr."coreSlotHolder" h
                          WHERE h."employeeId" = a."employeeId"
                            AND upper_inf(h."effectivePeriod")
                      )
                    ORDER BY a."attendanceDate" ASC, a."employeeId" ASC
                    LIMIT 1
                    """
                ),
                {"bc": branch_code, "am": anchor_monday, "sc": shift_code},
            ).fetchone()
            return int(row[0]) if row else None

        # ------------------------------------------------------------------
        # 1. CN1 (BVB) Kho Hàng — Rule 1.4 from Tuan_53.xlsx (3-week cycle)
        #    Ca1 -> T6 nghỉ, CN đảo Ca3
        #    Ca2 -> Full tuần, CN giữ Ca2
        #    Ca3 -> T7 nghỉ, CN đảo Ca1
        #    Xoay Thứ 2 hàng tuần: 1 -> 2 -> 3 -> 1
        # ------------------------------------------------------------------
        t_kh1, t_kh2, t_kh3 = _tpl("CN1_KH_Ca1"), _tpl("CN1_KH_Ca2"), _tpl("CN1_KH_Ca3")
        if all([t_kh1, t_kh2, t_kh3]) and "CN1" in branches:
            ca_templates = [t_kh1, t_kh2, t_kh3]
            for slot_no in (1, 2, 3):
                sid = _ensure_slot("CN1", "KH", slot_no, 3)
                emp_id = _week53_emp("CN1", f"CN1_KH_Ca{slot_no}")
                if emp_id:
                    _ensure_holder(sid, emp_id)
                for cw in (1, 2, 3):
                    # Slot advances each week: 1->2->3->1
                    pos = ((slot_no - 1 + cw - 1) % 3) + 1
                    for dow in range(1, 8):
                        tid = ca_templates[pos - 1]
                        if pos == 1:
                            if dow == 5:  # T6 nghỉ
                                tid = None
                            elif dow == 7:  # CN đảo Ca3
                                tid = t_kh3
                        elif pos == 3:
                            if dow == 6:  # T7 nghỉ
                                tid = None
                            elif dow == 7:  # CN đảo Ca1
                                tid = t_kh1
                        _ensure_pattern("CN1_KH_3", "CN1", "KH", 3, 3, cw, dow, slot_no, tid)

        # ------------------------------------------------------------------
        # 2. CN1 (BVB) Điều Phối — Rule 1.3 (tuần lẻ làm CN, tuần chẵn nghỉ CN)
        # ------------------------------------------------------------------
        t_dp = _tpl("CN1_DP_CD")
        if t_dp and "CN1" in branches:
            sid = _ensure_slot("CN1", "DP", 1, 1)
            emp_id = _week53_emp("CN1", "CN1_DP_CD")
            if emp_id:
                _ensure_holder(sid, emp_id)
            for cw in (1, 2):
                for dow in range(1, 8):
                    tid = None if (cw == 2 and dow == 7) else t_dp
                    _ensure_pattern("CN1_DP_2", "CN1", "DP", 1, 2, cw, dow, 1, tid)

        # ------------------------------------------------------------------
        # 3. CN2 (TC4) Kho Hàng — Rule 1.4 (đảo ca T2 mỗi 2 tuần)
        # ------------------------------------------------------------------
        t_c2_k1, t_c2_k2 = _tpl("CN2_KH_Ca1"), _tpl("CN2_KH_Ca2")
        if all([t_c2_k1, t_c2_k2]) and "CN2" in branches:
            for slot_no in (1, 2):
                sid = _ensure_slot("CN2", "KH", slot_no, 2)
                emp_id = _week53_emp("CN2", f"CN2_KH_Ca{slot_no}")
                if emp_id:
                    _ensure_holder(sid, emp_id)
                for cw in (1, 2):
                    pos = ((slot_no - 1 + (cw - 1)) % 2) + 1
                    tid = t_c2_k1 if pos == 1 else t_c2_k2
                    for dow in range(1, 8):
                        _ensure_pattern("CN2_KH_2", "CN2", "KH", 2, 2, cw, dow, slot_no, tid)

        # ------------------------------------------------------------------
        # 4. Staffing minimums (Section 2.1 of Tuan_53.xlsx)
        # ------------------------------------------------------------------
        for bc, dept, min_cnt in (("CN1", "KH", 2), ("CN2", "KH", 1), ("CN3", "KH", 1)):
            if bc not in branches:
                continue
            bid = branches[bc]
            exists = conn.execute(
                text(
                    'SELECT 1 FROM hr."coreStaffingRule" '
                    'WHERE "branchId" = :bid AND "deptCode" = :dc'
                ),
                {"bid": bid, "dc": dept},
            ).fetchone()
            if not exists:
                conn.execute(
                    text(
                        """
                        INSERT INTO hr."coreStaffingRule" ("branchId", "deptCode", "minHeadcount")
                        VALUES (:bid, :dc, :mc)
                        """
                    ),
                    {"bid": bid, "dc": dept, "mc": min_cnt},
                )
                rules_added += 1

    return {
        "slots_added": slots_added,
        "holders_added": holders_added,
        "patterns_added": pats_added,
        "staffing_rules_added": rules_added,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pg-url", default=os.environ.get("PG_URL", ""))
    args = ap.parse_args()
    if not args.pg_url:
        raise SystemExit("Provide --pg-url or set PG_URL.")
    stats = seed_rotation_rules(args.pg_url)
    print(f"Seeded Tuan_53 Nguyên Tắc rotation rules: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

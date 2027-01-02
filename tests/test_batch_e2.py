"""Batch E2 regression tests (M3-06, M3-08, M3-09, M3-10 / migration 088)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

import psycopg2


def _connect_pg() -> psycopg2.extensions.connection:
    pg_url = os.getenv("TEST_PG_URL")
    try:
        if pg_url:
            return psycopg2.connect(pg_url, connect_timeout=2)
        return psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)
    except psycopg2.OperationalError as exc:
        if os.getenv("REQUIRE_LIVE_PG") == "1":
            raise
        raise unittest.SkipTest(f"Local PG 18 not reachable: {exc}") from exc


class BatchE2Tests(unittest.TestCase):
    def test_migration_088_exists_and_uses_import_learned(self) -> None:
        mig_path = (
            Path(__file__).resolve().parent.parent
            / "db/migrations/088_batch_e2_alias_tx_brd_and_locked_punch_guard.sql"
        )
        sql_lines = [ln for ln in mig_path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("--")]
        sql = "\n".join(sql_lines)
        self.assertNotIn("'HR_MAP'", sql)
        self.assertIn("'IMPORT_LEARNED'", sql)
        self.assertIn("trCorePunchBlockLockedPeriod", sql)
        db_src = (Path(__file__).resolve().parent.parent / "app/db.py").read_text(encoding="utf-8")
        self.assertIn('AND NOT COALESCE("needsAttention", FALSE)', db_src)

    def test_m3_06_resolve_unresolved_saves_alias_without_generated_col_error(self) -> None:
        conn = _connect_pg()
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1;')
                branch_id = int(cur.fetchone()[0])
                cur.execute(
                    """
                    SELECT "employeeId", "employeeCode" FROM hr."coreEmployee"
                    WHERE "isCurrent" = TRUE ORDER BY "employeeId" LIMIT 2;
                    """
                )
                emps = cur.fetchall()
                emp_id, emp_code = emps[0]
                other_emp_code = emps[1][1] if len(emps) > 1 else emp_code
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2028-03-06', 'DRAFT', 7)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftTemplate" (
                        "shiftCode", "startLocal", "durationMin", "expectedPunches",
                        "validPeriod", "isCurrent", "versionNo", "effectiveStatus", "effectivePeriod"
                    ) VALUES (
                        'CN1_E2_CD', '08:00', 480, 2,
                        tstzrange('2026-01-01', NULL, '[)'), TRUE, 1, 'ACTIVE', daterange('2026-01-01', NULL, '[)')
                    );
                    """
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "scheduleGroup", "rowHash")
                    VALUES (%s, 'CN1_E2_CD', 'KHO_HANG', REPEAT('0', 64))
                    ON CONFLICT DO NOTHING;
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedUnresolvedEmployee" (
                        "branchId", "versionId", "shiftCode", "attendanceDate",
                        "sourceFile", "sourceTab", "rawName", "lookupKey", "status"
                    ) VALUES (
                        %s, %s, 'CN1_E2_CD', '2028-03-06'::date,
                        'e2.xlsx', 'CN1', 'E2 Unique Test Alias', 'e2 unique test alias', 'PENDING'
                    )
                    RETURNING "unresolvedId";
                    """,
                    (branch_id, vid),
                )
                uid = int(cur.fetchone()[0])
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                cur.execute(
                    """
                    SELECT * FROM hr."fnResolveUnresolvedScheduleEmployee"(
                        %s, %s, TRUE, 'hr@test.local', 'HR'
                    );
                    """,
                    (uid, str(emp_code)),
                )
                res = cur.fetchone()
                self.assertTrue(bool(res[3]))
                cur.execute("RESET ROLE;")
                cur.execute(
                    """
                    SELECT "aliasSource", "aliasKey"
                    FROM hr."coreEmployeeAlias"
                    WHERE "employeeId" = %s AND "aliasRaw" = 'E2 Unique Test Alias';
                    """,
                    (int(emp_id),),
                )
                alias_source, alias_key = cur.fetchone()
                self.assertEqual(alias_source, "IMPORT_LEARNED")
                self.assertTrue(alias_key)

                # Shared global alias owned by another employee with an overlapping future range
                # triggers exclusion_violation inside fnResolveUnresolvedScheduleEmployee and MUST NOT abort resolve.
                cur.execute("RESET ROLE;")
                cur.execute(
                    """
                    INSERT INTO hr."coreEmployeeAlias" (
                        "employeeId", "branchId", "aliasRaw", "effectivePeriod", "aliasSource"
                    ) VALUES (
                        %s, NULL, 'E2 Conflict Alias', daterange('2028-03-10', NULL, '[)'), 'MANUAL'
                    );
                    """,
                    (int(emp_id),),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedUnresolvedEmployee" (
                        "branchId", "versionId", "shiftCode", "attendanceDate",
                        "sourceFile", "sourceTab", "rawName", "lookupKey", "status"
                    ) VALUES (
                        %s, %s, 'CN1_E2_CD', '2028-03-07'::date,
                        'e2.xlsx', 'CN1', 'E2 Conflict Alias', 'e2 conflict alias', 'PENDING'
                    )
                    RETURNING "unresolvedId";
                    """,
                    (branch_id, vid),
                )
                uid2 = int(cur.fetchone()[0])
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                cur.execute(
                    """
                    SELECT * FROM hr."fnResolveUnresolvedScheduleEmployee"(
                        %s, %s, TRUE, 'hr@test.local', 'HR'
                    );
                    """,
                    (uid2, str(other_emp_code)),
                )
                res2 = cur.fetchone()
                self.assertFalse(bool(res2[3]))
            conn.rollback()
        finally:
            conn.close()

    def test_m3_08_and_m3_09_vw_prelim_review_unscheduled_and_tx_floor(self) -> None:
        conn = _connect_pg()
        try:
            with conn.cursor() as cur:
                # Open synthetic period 2026-10 so test never collides with live December lock state.
                cur.execute(
                    """
                    INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus")
                    VALUES ('2026-10-01', 'OPEN')
                    ON CONFLICT ("periodMonth") DO UPDATE SET "periodStatus" = 'OPEN';
                    """
                )
                cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1;')
                branch_id = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreEmployee" (
                        "employeeCode", "deviceEmployeeCode", "displayName", "branchId", "rowHash", "isActive"
                    ) VALUES (
                        'DEMO_E2_TX', '998877', 'Demo E2 TX', %s, REPEAT('0', 64), TRUE
                    ) RETURNING "employeeId";
                    """,
                    (branch_id,),
                )
                emp_id = int(cur.fetchone()[0])

                # 1. UNSCHEDULED punch on 2026-10-05 -> scheduleGroup MUST be 'UNSCHEDULED'.
                cur.execute(
                    """
                    INSERT INTO hr."corePunch" ("deviceEmployeeCode", "punchDate", "punchSource", "punchHash")
                    VALUES ('998877', '2026-10-05 08:00:00+07'::timestamptz, 'MITA', REPEAT('e', 64));
                    """
                )
                cur.execute(
                    """
                    SELECT "scheduleGroup" FROM hr."vwPrelimReview"
                    WHERE "employeeCode" = 'DEMO_E2_TX' AND "attendanceDate" = '2026-10-05'::date AND "shiftCode" = 'UNSCHEDULED';
                    """
                )
                u_row = cur.fetchone()
                self.assertIsNotNone(u_row)
                self.assertEqual(u_row[0], "UNSCHEDULED")

                # Seed APPROVED, day-locked schedule version for 2026-10-05..2026-10-11.
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2026-10-05', 'PUBLISHED', 7)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus")
                    VALUES (%s, 'KHO_HANG', 'APPROVED');
                    """,
                    (vid,),
                )
                for sc, start_t, dur_m in (
                    ("CN1_TX_E2_C1", "08:00", 600),
                    ("CN1_TX_E2_C2", "18:00", 240),
                ):
                    cur.execute(
                        """
                        INSERT INTO hr."coreShiftTemplate" (
                            "shiftCode", "startLocal", "durationMin", "expectedPunches",
                            "validPeriod", "isCurrent", "versionNo", "effectiveStatus", "effectivePeriod"
                        ) VALUES (
                            %s, %s::time, %s, 2,
                            tstzrange('2026-01-01', NULL, '[)'), TRUE, 1, 'ACTIVE', daterange('2026-01-01', NULL, '[)')
                        ) RETURNING "templateId";
                        """,
                        (sc, start_t, dur_m),
                    )
                    tid = int(cur.fetchone()[0])
                    cur.execute(
                        """
                        INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "scheduleGroup", "rowHash")
                        VALUES (%s, %s, 'KHO_HANG', REPEAT('0', 64))
                        ON CONFLICT DO NOTHING;
                        """,
                        (branch_id, sc),
                    )
                    if sc == "CN1_TX_E2_C1":
                        tid_tx1 = tid
                    else:
                        tid_tx2 = tid

                cur.execute("SELECT set_config('hr.actor_role', 'HR', TRUE);")
                # 2. TX-10H: 2026-10-06 single TX shift (duration=600) with 4 punches over 420m -> 600m total, 120m OT!
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin")
                    VALUES (%s, %s, %s, '2026-10-06'::date,
                            tstzrange('2026-10-06 08:00:00+07'::timestamptz, '2026-10-06 18:00:00+07'::timestamptz, '[)'), 'OVERRIDE');
                    """,
                    (vid, emp_id, tid_tx1),
                )
                for idx, hhmm in enumerate(("08:00", "10:00", "12:00", "15:00"), start=1):
                    cur.execute(
                        """
                        INSERT INTO hr."corePunch" ("deviceEmployeeCode", "punchDate", "punchSource", "punchHash")
                        VALUES ('998877', ('2026-10-06 ' || %s || ':00+07')::timestamptz, 'MITA', %s);
                        """,
                        (hhmm, f"f{idx}" + "0" * 62),
                    )
                cur.execute(
                    """
                    INSERT INTO hr."coreScheduleDayLock" ("branchId", "attendanceDate", "isLocked", "lockedBy", "lockedDate")
                    VALUES (%s, '2026-10-06'::date, TRUE, 'hr@test.local', clock_timestamp())
                    ON CONFLICT ("branchId", "attendanceDate") DO UPDATE SET "isLocked" = TRUE;
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    SELECT "totalWorkingMin", "dayMin", "nightMin", "otMin", "totalManDay"
                    FROM hr."vwPrelimReview"
                    WHERE "employeeCode" = 'DEMO_E2_TX' AND "attendanceDate" = '2026-10-06'::date;
                    """
                )
                tx_row = cur.fetchone()
                self.assertIsNotNone(tx_row)
                self.assertEqual(int(tx_row[0]), 600)
                self.assertEqual(int(tx_row[1]), 480)
                self.assertEqual(int(tx_row[2]), 0)
                self.assertEqual(int(tx_row[3]), 120)
                self.assertEqual(str(tx_row[4]), "1.00")

                # 3. BR-01.2: 2026-10-07 contiguous 2-shift TX day with 2 punches (08:00..18:00 = 600m) -> NO -60 deduction!
                for tid, s_iso, e_iso in (
                    (tid_tx1, "2026-10-07 08:00:00+07", "2026-10-07 18:00:00+07"),
                    (tid_tx2, "2026-10-07 18:00:00+07", "2026-10-07 22:00:00+07"),
                ):
                    cur.execute(
                        """
                        INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin")
                        VALUES (%s, %s, %s, '2026-10-07'::date, tstzrange(%s::timestamptz, %s::timestamptz, '[)'), 'OVERRIDE');
                        """,
                        (vid, emp_id, tid, s_iso, e_iso),
                    )
                for idx, hhmm in enumerate(("08:00", "18:00"), start=1):
                    cur.execute(
                        """
                        INSERT INTO hr."corePunch" ("deviceEmployeeCode", "punchDate", "punchSource", "punchHash")
                        VALUES ('998877', ('2026-10-07 ' || %s || ':00+07')::timestamptz, 'MITA', %s);
                        """,
                        (hhmm, f"a{idx}" + "0" * 62),
                    )
                cur.execute(
                    """
                    INSERT INTO hr."coreScheduleDayLock" ("branchId", "attendanceDate", "isLocked", "lockedBy", "lockedDate")
                    VALUES (%s, '2026-10-07'::date, TRUE, 'hr@test.local', clock_timestamp())
                    ON CONFLICT ("branchId", "attendanceDate") DO UPDATE SET "isLocked" = TRUE;
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    SELECT "totalWorkingMin", "dayMin", "nightMin", "otMin" FROM hr."vwPrelimReview"
                    WHERE "employeeCode" = 'DEMO_E2_TX' AND "attendanceDate" = '2026-10-07'::date
                    ORDER BY "startLocal" LIMIT 1;
                    """
                )
                c_row = cur.fetchone()
                self.assertEqual(int(c_row[0]), 600)
                self.assertEqual(int(c_row[1]), 600)
                self.assertEqual(int(c_row[2]), 0)
                self.assertEqual(int(c_row[3]), 0)

                # 4. BR-00.1: 2026-10-08 single shift with 990m (06:00..22:30) -> needsAttention=TRUE & exceptionReview=1!
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin")
                    VALUES (%s, %s, %s, '2026-10-08'::date,
                            tstzrange('2026-10-08 08:00:00+07'::timestamptz, '2026-10-08 18:00:00+07'::timestamptz, '[)'), 'OVERRIDE');
                    """,
                    (vid, emp_id, tid_tx1),
                )
                for idx, hhmm in enumerate(("06:00", "22:30"), start=1):
                    cur.execute(
                        """
                        INSERT INTO hr."corePunch" ("deviceEmployeeCode", "punchDate", "punchSource", "punchHash")
                        VALUES ('998877', ('2026-10-08 ' || %s || ':00+07')::timestamptz, 'MITA', %s);
                        """,
                        (hhmm, f"c{idx}" + "0" * 62),
                    )
                cur.execute(
                    """
                    INSERT INTO hr."coreScheduleDayLock" ("branchId", "attendanceDate", "isLocked", "lockedBy", "lockedDate")
                    VALUES (%s, '2026-10-08'::date, TRUE, 'hr@test.local', clock_timestamp())
                    ON CONFLICT ("branchId", "attendanceDate") DO UPDATE SET "isLocked" = TRUE;
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    SELECT "totalWorkingMin", "needsAttention", "exceptionReview"
                    FROM hr."vwPrelimReview"
                    WHERE "employeeCode" = 'DEMO_E2_TX' AND "attendanceDate" = '2026-10-08'::date;
                    """
                )
                hi_row = cur.fetchone()
                self.assertEqual(int(hi_row[0]), 990)
                self.assertTrue(bool(hi_row[1]))
                self.assertEqual(int(hi_row[2]), 1)
            conn.rollback()
        finally:
            conn.close()

    def test_m3_10_locked_period_blocks_new_core_punch_insert(self) -> None:
        conn = _connect_pg()
        try:
            with conn.cursor() as cur:
                # Seed an existing punch while period is OPEN, then LOCK the period.
                cur.execute(
                    """
                    INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus")
                    VALUES ('2026-11-01', 'OPEN')
                    ON CONFLICT ("periodMonth") DO UPDATE SET "periodStatus" = 'OPEN';
                    """
                )
                cur.execute(
                    """
                    INSERT INTO hr."corePunch" (
                        "deviceEmployeeCode", "punchDate", "punchSource", "punchHash"
                    ) VALUES (
                        '999999', '2026-11-14 08:00:00+07'::timestamptz, 'MITA', REPEAT('d', 64)
                    )
                    ON CONFLICT DO NOTHING;
                    """
                )
                cur.execute(
                    """
                    UPDATE hr."corePayrollPeriod" SET "periodStatus" = 'LOCKED'
                    WHERE "periodMonth" = '2026-11-01';
                    """
                )
                # Duplicate punch replay with ON CONFLICT DO NOTHING MUST succeed without 55000!
                cur.execute(
                    """
                    INSERT INTO hr."corePunch" (
                        "deviceEmployeeCode", "punchDate", "punchSource", "punchHash"
                    ) VALUES (
                        '999999', '2026-11-14 08:00:00+07'::timestamptz, 'MITA', REPEAT('d', 64)
                    )
                    ON CONFLICT DO NOTHING;
                    """
                )
                # Brand-new punch in the LOCKED month MUST fail with 55000!
                with self.assertRaises(psycopg2.Error) as ctx:
                    cur.execute("SAVEPOINT sp_lock;")
                    cur.execute(
                        """
                        INSERT INTO hr."corePunch" (
                            "deviceEmployeeCode", "punchDate", "punchSource", "punchHash"
                        ) VALUES (
                            '999999', '2026-11-15 08:00:00+07'::timestamptz, 'MITA', REPEAT('b', 64)
                        );
                        """
                    )
                self.assertEqual(ctx.exception.pgcode, "55000")
                self.assertIn("LOCKED", str(ctx.exception))
                cur.execute("ROLLBACK TO SAVEPOINT sp_lock;")
            conn.rollback()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

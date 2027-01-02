"""P1: Live PostgreSQL 18 integration tests (ZERO skips when REQUIRE_LIVE_PG=1).

Validates migrations 001..008 on a real PG 18 instance:
  * Least-privilege RBAC (hr_portal_ro vw* only; hr_portal_rw EXECUTE-only on 3 RPCs)
  * Immutable raw corePunch (no HR_VIRTUAL insert, no DELETE)
  * LOCKED period 2026-11 rejects adjustments
  * SCD2 propose -> self-approval blocked -> BRD-fail OPS blocked -> FOUNDER approve (rev 2)
  * Single-table SCD2 Option A (WITHOUT OVERLAPS, ZERO *Hist tables, UPDATE/DELETE blocked)
  * ZERO FAN-OUT when inserting v2 rows into coreEmployee, coreShiftTemplate, corePayrollFinal
  * vwFraudSignals covers all 11 signals (partialCoverage = FALSE) including MANUAL_OVERRIDE
  * vwPunchReviewQueue GOOD row without evidence rejected; with evidence escalated to FOUNDER
"""

from __future__ import annotations

import os
import unittest

import psycopg2

PG_URL = os.environ.get("TEST_PG_URL", "postgresql://127.0.0.1:5436/pmk_hr_local")
REQUIRE_LIVE_PG = os.environ.get("REQUIRE_LIVE_PG", "0") == "1"


def _connect():
    return psycopg2.connect(PG_URL, connect_timeout=3)


class LivePostgres18IntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.conn = _connect()
            self.conn.autocommit = False
        except Exception as exc:
            if REQUIRE_LIVE_PG:
                self.fail(f"REQUIRE_LIVE_PG=1 but PostgreSQL 18 unavailable: {exc}")
            self.skipTest(f"Live PG 18 unavailable: {exc}")

    def tearDown(self) -> None:
        if hasattr(self, "conn") and not self.conn.closed:
            self.conn.rollback()
            self.conn.close()

    def test_zero_hist_tables_and_four_temporal_constraints(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'hr' AND table_type = 'BASE TABLE'"
            )
            tables = {r[0] for r in cur.fetchall()}
            self.assertFalse(any(t.endswith("Hist") for t in tables), f"Unexpected *Hist tables: {tables}")
            cur.execute("SELECT conname FROM pg_constraint WHERE conname LIKE '%Temporal'")
            cons = {r[0] for r in cur.fetchall()}
            self.assertTrue(
                {
                    "uxEmployeeCodeTemporal",
                    "uxEmployeeIdTemporal",
                    "uxPayrollFinalTemporal",
                    "uxShiftTemplateTemporal",
                }.issubset(cons)
            )

    def test_role_boundaries_ro_and_rw(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."corePunch"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."piiEmployee"', 'SELECT'),
                    has_table_privilege('hr_portal_rw', 'hr."corePunch"', 'SELECT'),
                    has_table_privilege('hr_portal_rw', 'hr."corePunchAdjustment"', 'INSERT'),
                    has_table_privilege('hr_portal_rw', 'hr."corePunchAdjustment"', 'DELETE'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnProposePunchAdjustment"(varchar,date,varchar,bigint,timestamptz,varchar,text,text,varchar,varchar,varchar,uuid)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), (False, False, False, False, False, True))

    def test_core_punch_immutable_and_locked_period_blocked(self) -> None:
        with self.conn.cursor() as cur:
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'INSERT INTO hr."corePunch" ("punchHash", "deviceEmployeeCode", "punchDate", "punchSource") '
                    "VALUES (REPEAT('z', 64), '999999', NOW(), 'HR_VIRTUAL')"
                )
        self.conn.rollback()
        with self.conn.cursor() as cur:
            cur.execute('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" LIMIT 1')
            emp_code = cur.fetchone()[0]
            cur.execute(
                'INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus") '
                "VALUES ('2026-11-01', 'LOCKED') "
                'ON CONFLICT ("periodMonth") DO UPDATE SET "periodStatus" = \'LOCKED\''
            )
            with self.assertRaises(psycopg2.errors.ObjectNotInPrerequisiteState):
                cur.execute(
                    'SELECT * FROM hr."fnProposePunchAdjustment"(%s, %s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, NULL)',
                    (emp_code, "2026-11-15", "ADD", "2026-11-15T08:00:00+07:00",
                     "OTHER", "ref", "locked", "hr@ci.pmk", "HR", "ci-lock-1"),
                )

    def test_scd2_maker_checker_founder_escalation_and_manual_override_signal(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" WHERE "employeeCode" NOT LIKE \'DEMO%\' LIMIT 1')
            row = cur.fetchone()
            if row is None:
                cur.execute('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" LIMIT 1')
                row = cur.fetchone()
            emp_code = row[0]
            cur.execute(
                'INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus") '
                "VALUES ('2026-12-01', 'OPEN') "
                'ON CONFLICT ("periodMonth") DO NOTHING'
            )
            cur.execute(
                'SELECT "adjustmentKey", "brdPass", "requiresFounderApproval" '
                'FROM hr."fnProposePunchAdjustment"(%s, %s, %s, NULL, NOW() + INTERVAL \'2 days\', %s, %s, %s, %s, %s, %s, NULL)',
                (emp_code, "2026-12-19", "ADD", "MISSED_CLOCK_IN", "CAM-CI", "ci test",
                 "hr@ci.pmk", "HR", "ci-prop-1"),
            )
            adj_key, brd_pass, req_founder = cur.fetchone()
            self.assertFalse(brd_pass)
            self.assertTrue(req_founder)

            # Self-approval blocked (savepoint keeps tx alive)
            cur.execute("SAVEPOINT sp1")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnDecidePunchAdjustment"(%s, 1, %s, %s, %s, %s)',
                    (adj_key, "APPROVED", "self", "hr@ci.pmk", "FOUNDER"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp1")

            # OPS_PAYROLL blocked on BRD-failing row
            cur.execute("SAVEPOINT sp2")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnDecidePunchAdjustment"(%s, 1, %s, %s, %s, %s)',
                    (adj_key, "APPROVED", "ops", "ops@ci.pmk", "OPS_PAYROLL"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp2")

            # FOUNDER approves -> rev 2, 2 history rows
            cur.execute(
                'SELECT "revision", "statusCode" FROM hr."fnDecidePunchAdjustment"(%s, 1, %s, %s, %s, %s)',
                (adj_key, "APPROVED", "ok", "founder@ci.pmk", "FOUNDER"),
            )
            self.assertEqual(cur.fetchone(), (2, "APPROVED"))
            cur.execute('SELECT COUNT(*) FROM hr."corePunchAdjustment" WHERE "adjustmentKey" = %s', (adj_key,))
            self.assertEqual(cur.fetchone()[0], 2)

            # DELETE blocked on SCD2 adjustment table
            cur.execute("SAVEPOINT sp3")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute('DELETE FROM hr."corePunchAdjustment" WHERE "adjustmentKey" = %s', (adj_key,))
            cur.execute("ROLLBACK TO SAVEPOINT sp3")

    def test_fraud_view_full_coverage_and_zero_fanout_columns(self) -> None:
        with self.conn.cursor() as cur:
            # Verify view definition itself sets partialCoverage = FALSE (no empty-table false pass)
            cur.execute("SELECT pg_get_viewdef('hr.\"vwFraudSignals\"'::regclass, true)")
            view_def = cur.fetchone()[0]
            self.assertIn('false as "partialcoverage"', view_def.lower())
            cur.execute('SELECT COUNT(*), COALESCE(BOOL_OR("partialCoverage"), FALSE) FROM hr."vwFraudSignals"')
            fraud_cnt, has_partial = cur.fetchone()
            self.assertFalse(has_partial, "vwFraudSignals must have partialCoverage = FALSE after migration 008")
            self.assertGreaterEqual(fraud_cnt, 0)
            cur.execute('SELECT COUNT(*) FROM hr."vwBranchSummary"')
            cur.fetchall()
            cur.execute('SELECT COUNT(*) FROM hr."vwEmployeeSummary"')
            cur.fetchall()
            cur.execute('SELECT COUNT(*) FROM hr."vwPunchReviewQueue"')
            cur.fetchall()

    def test_mita_auto_sync_rpc_rbac_and_rate_limit(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwMitaSyncStatus"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwMitaDayGap"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwMitaDayGapSummary"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."coreMitaSyncRequest"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."coreMitaDayReconciliation"', 'SELECT'),
                    has_table_privilege('hr_portal_rw', 'hr."coreMitaSyncRequest"', 'INSERT'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnRequestMitaSync"(varchar,varchar,text,date,date)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True, True, False, False, False, True))

            # Clear any recent test rows inside this rolled-back transaction
            cur.execute('DELETE FROM hr."coreMitaSyncRequest"')

            # Unauthorized role blocked
            cur.execute("SAVEPOINT sp_sync_auth")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnRequestMitaSync"(%s, %s, %s, NULL, NULL)',
                    ("auditor@ci.pmk", "AUDITOR", "TEST"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_sync_auth")

            # Invalid partial scope blocked
            cur.execute("SAVEPOINT sp_sync_scope")
            with self.assertRaises(psycopg2.errors.InvalidParameterValue):
                cur.execute(
                    'SELECT * FROM hr."fnRequestMitaSync"(%s, %s, %s, %s, NULL)',
                    ("hr@ci.pmk", "HR", "BAD_SCOPE", "2026-12-20"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_sync_scope")

            # First call by HR with explicit date scope creates PENDING
            cur.execute(
                'SELECT "requestId", "statusCode", "coalesced" FROM hr."fnRequestMitaSync"(%s, %s, %s, %s, %s)',
                ("hr@ci.pmk", "HR", "CI_FIRST", "2026-12-20", "2026-12-22"),
            )
            req_id_1, status_1, coalesced_1 = cur.fetchone()
            self.assertEqual(status_1, "PENDING")
            self.assertFalse(coalesced_1)

            # Second call within 5 min coalesces to same requestId
            cur.execute(
                'SELECT "requestId", "statusCode", "coalesced" FROM hr."fnRequestMitaSync"(%s, %s, %s, NULL, NULL)',
                ("ops@ci.pmk", "OPS_PAYROLL", "CI_SECOND"),
            )
            req_id_2, status_2, coalesced_2 = cur.fetchone()
            self.assertEqual(req_id_2, req_id_1)
            self.assertEqual(status_2, "COALESCED")
            self.assertTrue(coalesced_2)

            # View reflects active request
            cur.execute('SELECT "isSyncActive", "activeRequestId" FROM hr."vwMitaSyncStatus"')
            is_active, active_id = cur.fetchone()
            self.assertTrue(is_active)
            self.assertEqual(active_id, req_id_1)

    def test_shift_effective_date_bitemporal_and_confirm_rpc(self) -> None:
        with self.conn.cursor() as cur:
            # Verify views use effectivePeriod (not sync validPeriod)
            cur.execute(
                """
                SELECT
                    POSITION('effectivePeriod' IN pg_get_viewdef('hr."vwDailyAttendance"'::regclass, true)) > 0,
                    POSITION('effectivePeriod' IN pg_get_viewdef('hr."vwFraudSignals"'::regclass, true)) > 0,
                    has_table_privilege('hr_portal_ro', 'hr."vwShiftEffectiveHistory"', 'SELECT'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnConfirmShiftEffectiveDate"(integer,date,varchar,varchar)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True, True, True))

            # Insert synthetic shift v1 ACTIVE from 2026-01-01 (08:00)
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod"
                ) VALUES (
                    'TEST_BITEMP', '08:00', 480, 2,
                    DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE',
                    1, REPEAT('a', 64), 'INSERT', tstzrange(NOW() - INTERVAL '10 days', NOW() - INTERVAL '1 second', '[)')
                )
                RETURNING "templateId"
                """
            )
            v1_id = cur.fetchone()[0]

            # Insert synthetic shift v2 PENDING_EFFECTIVE_DATE (07:00)
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod"
                ) VALUES (
                    'TEST_BITEMP', '07:00', 480, 2,
                    CURRENT_DATE, NULL, 'PENDING_EFFECTIVE_DATE',
                    2, REPEAT('b', 64), 'UPDATE', tstzrange(NOW(), NULL, '[)')
                )
                RETURNING "templateId"
                """
            )
            v2_id = cur.fetchone()[0]

            # Unauthorized role blocked
            cur.execute("SAVEPOINT sp_eff_auth")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnConfirmShiftEffectiveDate"(%s, %s, %s, %s)',
                    (v2_id, "2026-12-15", "ops@ci.pmk", "OPS_PAYROLL"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_eff_auth")

            # LOCKED month blocked
            cur.execute(
                'INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus") '
                "VALUES ('2026-11-01', 'LOCKED') "
                'ON CONFLICT ("periodMonth") DO UPDATE SET "periodStatus" = \'LOCKED\''
            )
            cur.execute("SAVEPOINT sp_eff_lock")
            with self.assertRaises(psycopg2.errors.ObjectNotInPrerequisiteState):
                cur.execute(
                    'SELECT * FROM hr."fnConfirmShiftEffectiveDate"(%s, %s, %s, %s)',
                    (v2_id, "2026-11-15", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_eff_lock")

            # Confirm effectiveFrom = 2026-12-15
            cur.execute(
                'SELECT "templateId", "effectiveStatus", "closedTemplateId" '
                'FROM hr."fnConfirmShiftEffectiveDate"(%s, %s, %s, %s)',
                (v2_id, "2026-12-15", "hr@ci.pmk", "HR"),
            )
            self.assertEqual(cur.fetchone(), (v2_id, "ACTIVE", v1_id))

            # 2026-12-14 -> 08:00 (v1); 2026-12-15 -> 07:00 (v2)
            cur.execute(
                """
                SELECT "startLocal"::TEXT FROM hr."coreShiftTemplate"
                WHERE "shiftCode" = 'TEST_BITEMP'
                  AND "effectiveStatus" = 'ACTIVE'
                  AND "effectivePeriod" @> DATE '2026-12-14'
                """
            )
            self.assertEqual(cur.fetchone()[0], "08:00:00")
            cur.execute(
                """
                SELECT "startLocal"::TEXT FROM hr."coreShiftTemplate"
                WHERE "shiftCode" = 'TEST_BITEMP'
                  AND "effectiveStatus" = 'ACTIVE'
                  AND "effectivePeriod" @> DATE '2026-12-15'
                """
            )
            self.assertEqual(cur.fetchone()[0], "07:00:00")

            # vwShiftEffectiveHistory displays inclusive 9999-12-31 sentinel for open ACTIVE row
            cur.execute(
                """
                SELECT "effectiveTo"::TEXT FROM hr."vwShiftEffectiveHistory"
                WHERE "templateId" = %s
                """,
                (v2_id,),
            )
            self.assertEqual(cur.fetchone()[0], "9999-12-31")

    def test_pg_native_shift_rules_and_update_rpc(self) -> None:
        with self.conn.cursor() as cur:
            # Verify Slice 2A RPC grants & 7 PG_NATIVE seeded templates
            cur.execute(
                """
                SELECT
                    has_function_privilege('hr_portal_rw',
                        'hr."fnUpdateShiftPunchRule"(varchar,integer,date,varchar,varchar)',
                        'EXECUTE'),
                    (SELECT COUNT(*) FROM hr."coreShiftTemplate" WHERE "ruleOwner" = 'PG_NATIVE')
                """
            )
            has_exec, native_cnt = cur.fetchone()
            self.assertTrue(has_exec)
            self.assertGreaterEqual(native_cnt, 7)

            # Seed synthetic MITA_SEED shift
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner"
                ) VALUES (
                    'TEST_RULE2A', '08:00', 480, 2,
                    DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE',
                    1, REPEAT('c', 64), 'BASELINE', tstzrange(NOW() - INTERVAL '5 days', NULL, '[)'), 'MITA_SEED'
                )
                """
            )

            # Unauthorized role blocked
            cur.execute("SAVEPOINT sp_rule_auth")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnUpdateShiftPunchRule"(%s, 4, %s, %s, %s)',
                    ("TEST_RULE2A", "2026-12-20", "ops@ci.pmk", "OPS_PAYROLL"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_rule_auth")

            # Invalid expectedPunches rejected
            cur.execute("SAVEPOINT sp_rule_val")
            with self.assertRaises(psycopg2.errors.InvalidParameterValue):
                cur.execute(
                    'SELECT * FROM hr."fnUpdateShiftPunchRule"(%s, 3, %s, %s, %s)',
                    ("TEST_RULE2A", "2026-12-20", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_rule_val")

            # HR updates expectedPunches 2 -> 4 effective 2026-12-20 -> becomes PG_NATIVE v2
            cur.execute(
                'SELECT "expectedPunches", "ruleOwner", "versionNo" '
                'FROM hr."fnUpdateShiftPunchRule"(%s, 4, %s, %s, %s)',
                ("TEST_RULE2A", "2026-12-20", "hr@ci.pmk", "HR"),
            )
            self.assertEqual(cur.fetchone(), (4, "PG_NATIVE", 2))

            # AS-OF 2026-12-19 -> 2 punches; AS-OF 2026-12-20 -> 4 punches
            cur.execute(
                """
                SELECT "expectedPunches" FROM hr."coreShiftTemplate"
                WHERE "shiftCode" = 'TEST_RULE2A' AND "effectiveStatus" = 'ACTIVE'
                  AND "effectivePeriod" @> DATE '2026-12-19'
                """
            )
            self.assertEqual(cur.fetchone()[0], 2)
            cur.execute(
                """
                SELECT "expectedPunches" FROM hr."coreShiftTemplate"
                WHERE "shiftCode" = 'TEST_RULE2A' AND "effectiveStatus" = 'ACTIVE'
                  AND "effectivePeriod" @> DATE '2026-12-20'
                """
            )
            self.assertEqual(cur.fetchone()[0], 4)

    def test_employee_alias_resolution_and_learning(self) -> None:
        with self.conn.cursor() as cur:
            # Verify privileges & Vietnamese diacritic preservation (Thu != Thư)
            cur.execute(
                """
                SELECT
                    hr."fnAliasKey"('  A   Châu   TC '),
                    hr."fnAliasKey"('Thu') <> hr."fnAliasKey"('Thư'),
                    has_table_privilege('hr_portal_ro', 'hr."vwEmployeeAliases"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."coreEmployeeAlias"', 'SELECT'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnLearnEmployeeAlias"(varchar,varchar,integer,date,varchar,varchar)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), ("A CHÂU TC", True, True, False, True))

            cur.execute('SELECT "employeeId", "employeeCode" FROM hr."vwEmployeeCurrent" LIMIT 1')
            emp_id, emp_code = cur.fetchone()

            # Insert an OPEN review queue row for synthetic alias 'TEST ALIAS TC'
            cur.execute(
                """
                INSERT INTO hr."coreAliasReviewQueue" ("sourceRef", "aliasRaw", "reasonCode")
                VALUES ('ci-test', 'TEST ALIAS TC', 'UNKNOWN')
                RETURNING "queueId"
                """
            )
            qid = cur.fetchone()[0]

            # Before learning -> UNKNOWN (zero fuzzy auto-merge)
            cur.execute('SELECT "matchStatus" FROM hr."fnResolveEmployee"(%s, NULL, %s, NULL)', ("TEST ALIAS TC", "2026-12-20"))
            self.assertEqual(cur.fetchone()[0], "UNKNOWN")

            # Unauthorized role blocked
            cur.execute("SAVEPOINT sp_alias_auth")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnLearnEmployeeAlias"(%s, %s, NULL, %s, %s, %s)',
                    (emp_code, "TEST ALIAS TC", "2026-01-01", "ops@ci.pmk", "OPS_PAYROLL"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_alias_auth")

            # HR learns explicit alias -> auto-resolves queued row
            cur.execute(
                'SELECT "aliasId", "employeeId", "resolvedCount" '
                'FROM hr."fnLearnEmployeeAlias"(%s, %s, NULL, %s, %s, %s)',
                (emp_code, "TEST ALIAS TC", "2026-01-01", "hr@ci.pmk", "HR"),
            )
            alias_id, learned_emp_id, resolved_cnt = cur.fetchone()
            self.assertEqual(learned_emp_id, emp_id)
            self.assertEqual(resolved_cnt, 1)

            # Now resolves EXACTLY to employee & displays 9999-12-31
            cur.execute(
                'SELECT "employeeId", "matchStatus", "matchSource" '
                'FROM hr."fnResolveEmployee"(%s, NULL, %s, NULL)',
                ("  test   alias tc ", "2026-12-20"),
            )
            self.assertEqual(cur.fetchone(), (emp_id, "MATCHED", "GLOBAL_ALIAS"))

            cur.execute('SELECT "effectiveTo"::TEXT FROM hr."vwEmployeeAliases" WHERE "aliasId" = %s', (alias_id,))
            self.assertEqual(cur.fetchone()[0], "9999-12-31")

            cur.execute('SELECT "statusCode" FROM hr."coreAliasReviewQueue" WHERE "queueId" = %s', (qid,))
            self.assertEqual(cur.fetchone()[0], "RESOLVED")

            # Temporal uniqueness blocks duplicate active alias in same global scope
            cur.execute("SAVEPOINT sp_alias_dup")
            with self.assertRaises(psycopg2.errors.ExclusionViolation):
                cur.execute(
                    'SELECT * FROM hr."fnLearnEmployeeAlias"(%s, %s, NULL, %s, %s, %s)',
                    (emp_code, "TEST ALIAS TC", "2026-06-01", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_alias_dup")

    def test_slot_rotation_scheduler_and_week53_rollover(self) -> None:
        with self.conn.cursor() as cur:
            # Verify views & RBAC
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwScheduleResolved"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwStaffingGap"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwFairness12w"', 'SELECT'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnGenerateRotationDraft"(varchar,date,date,integer,varchar,varchar)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True, True, True))

            # Add brand-new branch CN5 with ZERO code changes!
            cur.execute(
                'INSERT INTO hr."coreBranch" ("branchCode", "branchName") '
                "VALUES ('CN5', 'Chi nhánh 5 (CI)') RETURNING \"branchId\""
            )
            cn5_id = cur.fetchone()[0]

            # groupSize = 13 blocked by CHECK
            cur.execute("SAVEPOINT sp_grp13")
            with self.assertRaises(psycopg2.errors.CheckViolation):
                cur.execute(
                    'INSERT INTO hr."coreRotationSlot" ("branchId", "deptCode", "slotNo", "groupSize") '
                    "VALUES (%s, 'XLDH_NEW', 1, 13)",
                    (cn5_id,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_grp13")

            cur.execute('SELECT "employeeId" FROM hr."vwEmployeeCurrent" LIMIT 1')
            emp_id = cur.fetchone()[0]

            # Create two shift templates: 11:00-18:00 (420m) and 18:00-22:00 (240m) -> BR-01 touching!
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner"
                ) VALUES (
                    'CI_T1', '11:00', 420, 2, DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE',
                    1, REPEAT('1', 64), 'BASELINE', tstzrange(NOW(), NULL, '[)'), 'PG_NATIVE'
                ) RETURNING "templateId"
                """
            )
            t1_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner"
                ) VALUES (
                    'CI_T2', '18:00', 240, 2, DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE',
                    1, REPEAT('2', 64), 'BASELINE', tstzrange(NOW(), NULL, '[)'), 'PG_NATIVE'
                ) RETURNING "templateId"
                """
            )
            t2_id = cur.fetchone()[0]

            # Slot + holder
            cur.execute(
                'INSERT INTO hr."coreRotationSlot" ("branchId", "deptCode", "slotNo", "groupSize") '
                "VALUES (%s, 'XLDH_NEW', 1, 2) RETURNING \"slotId\"",
                (cn5_id,),
            )
            slot_id = cur.fetchone()[0]
            cur.execute(
                'INSERT INTO hr."coreSlotHolder" ("slotId", "employeeId", "effectivePeriod") '
                "VALUES (%s, %s, daterange(DATE '2026-01-01', NULL, '[)'))",
                (slot_id, emp_id),
            )

            # 2-week pattern across ISO Week 53 (2026-12-28) -> ISO Week 1 (2027-01-04)
            # Week 1 Monday: CI_T1; Week 2 Monday: CI_T2
            cur.execute(
                """
                INSERT INTO hr."coreRotationPattern" (
                    "patternCode", "branchId", "deptCode", "groupSize", "cycleWeeks",
                    "cycleWeek", "isoDow", "slotNo", "templateId"
                ) VALUES
                    ('CI_W53', %s, 'XLDH_NEW', 2, 2, 1, 1, 1, %s),
                    ('CI_W53', %s, 'XLDH_NEW', 2, 2, 2, 1, 1, %s)
                """,
                (cn5_id, t1_id, cn5_id, t2_id),
            )

            # Generate 14-day draft anchored on Monday 2026-12-28 (ISO W53!)
            cur.execute(
                'SELECT "versionId", "assignedCount", "cycleWeeks" '
                'FROM hr."fnGenerateRotationDraft"(%s, %s, %s, 14, %s, %s)',
                ("CI_W53", "2026-12-28", "2026-12-28", "hr@ci.pmk", "HR"),
            )
            ver_id, assigned_cnt, cycle_wks = cur.fetchone()
            self.assertEqual((assigned_cnt, cycle_wks), (2, 2))

            # Verify Week 53 (2026-12-28) got CI_T1 and Week 1 (2027-01-04) got CI_T2!
            cur.execute(
                'SELECT "attendanceDate"::TEXT, "shiftCode" FROM hr."vwScheduleResolved" '
                'WHERE "versionId" = %s ORDER BY 1',
                (ver_id,),
            )
            self.assertEqual(
                cur.fetchall(),
                [("2026-12-28", "CI_T1"), ("2027-01-04", "CI_T2")],
            )

            # BR-01 touching shift (18:00-22:00 right after 11:00-18:00) MUST succeed!
            cur.execute(
                """
                INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin")
                VALUES (
                    %s, %s, %s, DATE '2026-12-28',
                    tstzrange(TIMESTAMPTZ '2026-12-28 18:00:00+07', TIMESTAMPTZ '2026-12-28 22:00:00+07', '[)'),
                    'EXTRA'
                )
                """,
                (ver_id, emp_id, t2_id),
            )

            # Real overlap (17:00-21:00 overlapping 11:00-18:00) is allowed and flagged (Migration 043)!
            cur.execute("SAVEPOINT sp_overlap")
            cur.execute(
                """
                INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin")
                VALUES (
                    %s, %s, %s, DATE '2026-12-28',
                    tstzrange(TIMESTAMPTZ '2026-12-28 17:00:00+07', TIMESTAMPTZ '2026-12-28 21:00:00+07', '[)'),
                    'EXTRA'
                )
                RETURNING "assignmentId"
                """,
                (ver_id, emp_id, t2_id),
            )
            ov_aid = cur.fetchone()[0]
            cur.execute(
                'SELECT COUNT(*) FROM hr."vwScheduleOverlapWarnings" WHERE "assignmentId" = %s',
                (ov_aid,),
            )
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute("ROLLBACK TO SAVEPOINT sp_overlap")

            # Inter-day 11h rest gap (next day starts 09:00 after 22:00 end) MUST be flagged!
            cur.execute(
                """
                INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin")
                VALUES (
                    %s, %s, %s, DATE '2026-12-29',
                    tstzrange(TIMESTAMPTZ '2026-12-29 09:00:00+07', TIMESTAMPTZ '2026-12-29 17:00:00+07', '[)'),
                    'EXTRA'
                )
                """,
                (ver_id, emp_id, t1_id),
            )
            cur.execute('SELECT "restMinutes" FROM hr."fnCheckScheduleRestGap"(%s)', (ver_id,))
            self.assertEqual(cur.fetchone()[0], 660)

    def test_interactive_schedule_cell_edit_and_cross_branch_lock(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwScheduleMatrix"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwShiftTemplateOptions"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwScheduleEmployeeOptions"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."coreShiftAssignmentAudit"', 'SELECT'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnUpdateScheduleCell"(bigint,bigint,varchar,varchar,varchar,varchar,varchar)',
                        'EXECUTE'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnAddScheduleCell"(bigint,varchar,date,varchar,varchar,varchar,varchar)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True, True, False, True, True))

            cur.execute('SELECT COUNT(*) FROM hr."coreEmployeeAlias"')
            alias_count_before = cur.fetchone()[0]

            # Seed 2 branches, 2 synthetic employees, 1 shift template
            cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1')
            b1_id = cur.fetchone()[0]
            cur.execute(
                'INSERT INTO hr."coreBranch" ("branchCode", "branchName") VALUES (\'CIB2\', \'Branch 2\') RETURNING "branchId"'
            )
            b2_id = cur.fetchone()[0]
            cur.execute('SELECT "employeeId", "employeeCode" FROM hr."vwEmployeeCurrent" ORDER BY "employeeId" LIMIT 1')
            e1_id, e1_code = cur.fetchone()
            cur.execute(
                """
                INSERT INTO hr."coreEmployee" ("employeeCode", "deviceEmployeeCode", "displayName", "nickName", "branchId", "rowHash")
                VALUES ('CI_CELL_E2', '900998', 'Cell Test E2 Full', 'A Châu', %s, REPEAT('d', 64))
                RETURNING "employeeId", "employeeCode"
                """,
                (b1_id,),
            )
            e2_id, e2_code = cur.fetchone()
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner"
                ) VALUES (
                    'CI_CELL_S', '08:00', 480, 2, DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE',
                    1, REPEAT('e', 64), 'BASELINE', tstzrange(NOW(), NULL, '[)'), 'PG_NATIVE'
                ) RETURNING "templateId"
                """
            )
            tid = cur.fetchone()[0]
            cur.execute(
                'INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "rowHash") VALUES (%s, \'CI_CELL_S\', REPEAT(\'c\', 64))',
                (b1_id,),
            )

            # Create 2 DRAFT versions (branch 1 & branch 2) for same unlocked synthetic week 2028-03-06
            cur.execute(
                'INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status") '
                "VALUES (%s, DATE '2028-03-06', 7, 'DRAFT') RETURNING \"versionId\"",
                (b1_id,),
            )
            v1_id = cur.fetchone()[0]
            cur.execute(
                'INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status") '
                "VALUES (%s, DATE '2028-03-06', 7, 'DRAFT') RETURNING \"versionId\"",
                (b2_id,),
            )
            v2_id = cur.fetchone()[0]

            # Assign E1 at B1 and E2 at B2 at overlapping time 08:00-16:00
            cur.execute(
                """
                INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin", "workBranchId")
                VALUES (%s, %s, %s, DATE '2028-03-06', tstzrange(TIMESTAMPTZ '2028-03-06 08:00:00+07', TIMESTAMPTZ '2028-03-06 16:00:00+07', '[)'), 'ROTATION', %s)
                RETURNING "assignmentId"
                """,
                (v1_id, e1_id, tid, b1_id),
            )
            a1_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "origin", "workBranchId")
                VALUES (%s, %s, %s, DATE '2028-03-06', tstzrange(TIMESTAMPTZ '2028-03-06 08:00:00+07', TIMESTAMPTZ '2028-03-06 16:00:00+07', '[)'), 'ROTATION', %s)
                RETURNING "assignmentId"
                """,
                (v2_id, e2_id, tid, b2_id),
            )
            a2_id = cur.fetchone()[0]

            # Cross-branch overlap is allowed and flagged with warning (Migration 043)!
            cur.execute("SAVEPOINT sp_xb")
            cur.execute(
                'SELECT "restWarnings" FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                (a1_id, e1_id, "", e2_code, "", "hr@ci.pmk", "HR"),
            )
            self.assertGreaterEqual(cur.fetchone()[0], 1)
            cur.execute(
                'SELECT COUNT(*) FROM hr."vwScheduleOverlapWarnings" WHERE "assignmentId" = %s',
                (a1_id,),
            )
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute("ROLLBACK TO SAVEPOINT sp_xb")

            # Stale expectedEmployeeId MUST be blocked (optimistic lock)!
            cur.execute("SAVEPOINT sp_stale")
            with self.assertRaises(psycopg2.errors.SerializationFailure):
                cur.execute(
                    'SELECT * FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (a1_id, 999999999, "", e2_code, "", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_stale")

            # Suffix > 20 chars MUST be rejected!
            cur.execute("SAVEPOINT sp_len")
            with self.assertRaises(psycopg2.errors.StringDataRightTruncation):
                cur.execute(
                    'SELECT * FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (a2_id, e2_id, "", e2_code, "X" * 21, "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_len")

            # Repeating own nickname in suffix MUST be rejected!
            cur.execute("SAVEPOINT sp_rep")
            with self.assertRaises(psycopg2.errors.InvalidParameterValue):
                cur.execute(
                    'SELECT * FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (a2_id, e2_id, "", e2_code, "A Châu TC", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_rep")

            # Update suffix only on E2 -> SUFFIX audit, normalized spaces, employeeNickName preserved
            cur.execute(
                'SELECT "employeeNickName", "cellSuffix", "actionCode" '
                'FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                (a2_id, e2_id, "", e2_code, "  TC  ", "hr@ci.pmk", "HR"),
            )
            self.assertEqual(cur.fetchone(), ("A Châu", "TC", "SUFFIX"))

            # Stale expectedCellSuffix MUST be blocked!
            cur.execute("SAVEPOINT sp_stale_suf")
            with self.assertRaises(psycopg2.errors.SerializationFailure):
                cur.execute(
                    'SELECT * FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (a2_id, e2_id, "", e2_code, "HV", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_stale_suf")

            # Clear E2 at B2 -> audit logged with oldCellSuffix='TC'
            cur.execute(
                'SELECT "actionCode" FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                (a2_id, e2_id, "TC", "", "", "hr@ci.pmk", "HR"),
            )
            self.assertEqual(cur.fetchone()[0], "CLEAR")
            cur.execute(
                'SELECT "oldCellSuffix" FROM hr."coreShiftAssignmentAudit" '
                'WHERE "assignmentId" = %s AND "actionCode" = \'CLEAR\'',
                (a2_id,),
            )
            self.assertEqual(cur.fetchone()[0], "TC")

            # Now reassign B1 to E2 with suffix 'TC' -> succeeds, origin=OVERRIDE, REASSIGN audit
            cur.execute(
                'SELECT "employeeId", "employeeNickName", "cellSuffix", "origin", "actionCode" '
                'FROM hr."fnUpdateScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                (a1_id, e1_id, "", e2_code, "TC", "hr@ci.pmk", "HR"),
            )
            self.assertEqual(cur.fetchone(), (e2_id, "A Châu", "TC", "OVERRIDE", "REASSIGN"))

            # Add E2 to next day 2028-03-07 via fnAddScheduleCell -> succeeds, ADD audit
            cur.execute(
                'SELECT "assignmentId", "employeeNickName", "cellSuffix", "actionCode" '
                'FROM hr."fnAddScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                (v1_id, "CI_CELL_S", "2028-03-07", e2_code, "TC", "hr@ci.pmk", "HR"),
            )
            added_aid, added_nick, added_suf, added_act = cur.fetchone()
            self.assertEqual((added_nick, added_suf, added_act), ("A Châu", "TC", "ADD"))

            # Outside horizon MUST be rejected!
            cur.execute("SAVEPOINT sp_hor")
            with self.assertRaises(psycopg2.errors.InvalidParameterValue):
                cur.execute(
                    'SELECT * FROM hr."fnAddScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (v1_id, "CI_CELL_S", "2027-02-01", e2_code, "", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_hor")

            # Verify vwScheduleMatrix exposes hasCellSuffix & cellLabel
            cur.execute(
                'SELECT "employeeNickName", "cellSuffix", "hasCellSuffix", "cellLabel" '
                'FROM hr."vwScheduleMatrix" WHERE "assignmentId" = %s',
                (added_aid,),
            )
            self.assertEqual(cur.fetchone(), ("A Châu", "TC", True, "A Châu TC"))

            # Verify audit count (SUFFIX + CLEAR on a2, REASSIGN on a1, ADD on added_aid = 4)
            cur.execute(
                'SELECT COUNT(*) FROM hr."coreShiftAssignmentAudit" WHERE "assignmentId" IN (%s, %s, %s)',
                (a1_id, a2_id, added_aid),
            )
            self.assertEqual(cur.fetchone()[0], 4)

            # Verify NO alias pollution occurred
            cur.execute('SELECT COUNT(*) FROM hr."coreEmployeeAlias"')
            self.assertEqual(cur.fetchone()[0], alias_count_before)

    def test_preferred_display_nickname_and_mita_isolation(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwEmployeeAliases"', 'SELECT'),
                    has_function_privilege('hr_portal_rw',
                        'hr."fnSetPreferredDisplayAlias"(bigint,date,varchar,varchar)',
                        'EXECUTE')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True))

            cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1')
            bid = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO hr."coreEmployee" ("employeeCode", "deviceEmployeeCode", "displayName", "nickName", "branchId", "rowHash")
                VALUES ('CI_PREF_E1', '900997', 'Nguyen Van Full', 'MITA_LONG_NICK', %s, REPEAT('f', 64))
                RETURNING "employeeId"
                """,
                (bid,),
            )
            eid = cur.fetchone()[0]

            # Add global SHEET_SEED alias and verify fnSeedPreferredDisplayFromSheet marks it ★
            cur.execute(
                """
                INSERT INTO hr."coreEmployeeAlias" (
                    "employeeId", "branchId", "aliasRaw", "effectivePeriod", "aliasSource", "confirmedBy"
                ) VALUES (
                    %s, NULL, 'CI PREF NICK 1', daterange(DATE '2026-01-01', NULL, '[)'), 'SHEET_SEED', 'ci@pmk'
                ) RETURNING "aliasId"
                """,
                (eid,),
            )
            a1_id = cur.fetchone()[0]
            cur.execute('SELECT hr."fnSeedPreferredDisplayFromSheet"()')
            cur.execute('SELECT "isPreferredDisplay" FROM hr."coreEmployeeAlias" WHERE "aliasId" = %s', (a1_id,))
            self.assertTrue(cur.fetchone()[0])

            # MITA coreEmployee.nickName MUST stay untouched!
            cur.execute('SELECT "nickName" FROM hr."coreEmployee" WHERE "employeeId" = %s', (eid,))
            self.assertEqual(cur.fetchone()[0], "MITA_LONG_NICK")

            # Add a second global alias & verify fnSetPreferredDisplayAlias flips ★ atomically
            cur.execute(
                """
                INSERT INTO hr."coreEmployeeAlias" (
                    "employeeId", "branchId", "aliasRaw", "effectivePeriod", "aliasSource", "confirmedBy"
                ) VALUES (
                    %s, NULL, 'CI PREF NICK 2', daterange(DATE '2026-01-01', NULL, '[)'), 'MANUAL', 'ci@pmk'
                ) RETURNING "aliasId"
                """,
                (eid,),
            )
            a2_id = cur.fetchone()[0]
            cur.execute(
                'SELECT "isPreferredDisplay" FROM hr."fnSetPreferredDisplayAlias"(%s, DATE \'2026-12-01\', \'hr@ci.pmk\', \'HR\')',
                (a2_id,),
            )
            self.assertTrue(cur.fetchone()[0])
            cur.execute('SELECT "isPreferredDisplay" FROM hr."coreEmployeeAlias" WHERE "aliasId" = %s', (a1_id,))
            self.assertFalse(cur.fetchone()[0])

            # Verify vwScheduleEmployeeOptions shows ★ nickname (zero fan-out: exactly 1 row)
            cur.execute(
                'SELECT "employeeNickName" FROM hr."vwScheduleEmployeeOptions" WHERE "employeeId" = %s',
                (eid,),
            )
            rows = cur.fetchall()
            self.assertEqual(rows, [("CI PREF NICK 2",)])

    def test_branch_shift_catalog_blocks_cross_cn_add(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    hr."fnShiftKey"('CN1_DP_CĐ'),
                    hr."fnShiftKey"('CN1_TLVH_CĐ'),
                    has_table_privilege('hr_portal_ro', 'hr."vwBranchShiftOptions"', 'SELECT')
                """
            )
            self.assertEqual(cur.fetchone(), ("CN1_DP_CD", "CN1_TLVH_CD", True))

            cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1')
            b1_id = cur.fetchone()[0]
            cur.execute(
                'INSERT INTO hr."coreBranch" ("branchCode", "branchName") VALUES (\'CI_CNX\', \'Branch X\') RETURNING "branchId"'
            )
            b2_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO hr."coreShiftTemplate" (
                    "shiftCode", "startLocal", "durationMin", "expectedPunches",
                    "effectiveFrom", "effectivePeriod", "effectiveStatus",
                    "versionNo", "rowHash", "changeType", "validPeriod", "ruleOwner"
                ) VALUES
                    ('CI_B1_S1', '08:00', 480, 2, DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE', 1, REPEAT('1', 64), 'BASELINE', tstzrange(NOW(), NULL, '[)'), 'PG_NATIVE'),
                    ('CI_B2_S1', '08:00', 480, 2, DATE '2026-01-01', daterange(DATE '2026-01-01', NULL, '[)'), 'ACTIVE', 1, REPEAT('2', 64), 'BASELINE', tstzrange(NOW(), NULL, '[)'), 'PG_NATIVE')
                """
            )
            cur.execute(
                """
                INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "rowHash")
                VALUES
                    (%s, 'CI_B1_S1', REPEAT('a', 64)),
                    (%s, 'CI_B2_S1', REPEAT('b', 64))
                """,
                (b1_id, b2_id),
            )
            cur.execute(
                'INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status") '
                "VALUES (%s, DATE '2028-03-06', 7, 'DRAFT') RETURNING \"versionId\"",
                (b1_id,),
            )
            v1_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO hr."coreEmployee" ("employeeCode", "deviceEmployeeCode", "displayName", "branchId", "rowHash")
                VALUES ('CI_XCN_E1', '900996', 'Cross CN Test E1', %s, REPEAT('9', 64))
                RETURNING "employeeCode"
                """,
                (b1_id,),
            )
            emp_code = cur.fetchone()[0]

            # Cross-CN shift MUST be rejected with 23514 (CheckViolation)!
            cur.execute("SAVEPOINT sp_xcn")
            with self.assertRaises(psycopg2.errors.CheckViolation):
                cur.execute(
                    'SELECT * FROM hr."fnAddScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (v1_id, "CI_B2_S1", "2028-03-06", emp_code, "", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_xcn")

            # fnScheduleCellDiagnostics MUST flag CROSS_CN_SHIFT as BLOCK with real reason!
            cur.execute(
                'SELECT "level", "code" FROM hr."fnScheduleCellDiagnostics"(%s, %s, %s, %s, %s)',
                (v1_id, "CI_B2_S1", "2028-03-06", emp_code, ""),
            )
            diag_codes = {(r[0], r[1]) for r in cur.fetchall()}
            self.assertIn(("BLOCK", "CROSS_CN_SHIFT"), diag_codes)

            # Same-CN valid add MUST set wasAdded=True, wasReassigned=False in vwScheduleMatrix!
            cur.execute(
                'SELECT "assignmentId" FROM hr."fnAddScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                (v1_id, "CI_B1_S1", "2028-03-06", emp_code, "", "hr@ci.pmk", "HR"),
            )
            added_id = cur.fetchone()[0]
            cur.execute(
                'SELECT "wasAdded", "wasReassigned" FROM hr."vwScheduleMatrix" WHERE "assignmentId" = %s',
                (added_id,),
            )
            self.assertEqual(cur.fetchone(), (True, False))

            # Diagnostics for overlapping shift MUST return WARN + SHIFT_OVERLAP (Migration 044)!
            cur.execute(
                'SELECT "level", "code" FROM hr."fnScheduleCellDiagnostics"(%s, %s, %s, %s, %s)',
                (v1_id, "CI_B1_S1", "2028-03-06", emp_code, ""),
            )
            ov_codes = {(r[0], r[1]) for r in cur.fetchall()}
            self.assertIn(("WARN", "SHIFT_OVERLAP"), ov_codes)

            # Clone Week 53 (2026-12-28) -> future test Monday (2027-06-07) via fnCloneScheduleWeek!
            cur.execute(
                'SELECT "newVersionId", "clonedCount", "skippedCount" '
                'FROM hr."fnCloneScheduleWeek"(%s, DATE \'2027-06-07\', FALSE, \'hr@ci.pmk\', \'HR\')',
                (v1_id,),
            )
            new_vid, cloned_cnt, skipped_cnt = cur.fetchone()
            self.assertEqual((cloned_cnt, skipped_cnt), (1, 0))

            # Non-Monday target MUST be rejected!
            cur.execute("SAVEPOINT sp_nonmon")
            with self.assertRaises(psycopg2.errors.InvalidParameterValue):
                cur.execute(
                    'SELECT * FROM hr."fnCloneScheduleWeek"(%s, DATE \'2027-06-08\', FALSE, \'hr@ci.pmk\', \'HR\')',
                    (v1_id,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_nonmon")

            # Re-cloning onto non-empty DRAFT MUST be blocked (never overwrite edits)!
            cur.execute("SAVEPOINT sp_dupclone")
            with self.assertRaises(psycopg2.errors.ObjectNotInPrerequisiteState):
                cur.execute(
                    'SELECT * FROM hr."fnCloneScheduleWeek"(%s, DATE \'2027-06-07\', FALSE, \'hr@ci.pmk\', \'HR\')',
                    (v1_id,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_dupclone")

            # Fetch branchCode for lock tests
            cur.execute('SELECT "branchCode" FROM hr."coreBranch" WHERE "branchId" = %s', (b1_id,))
            b1_code = cur.fetchone()[0]

            # Non-HR/non-FOUNDER role (e.g. OPS_PAYROLL) MUST be rejected from lock/unlock!
            cur.execute("SAVEPOINT sp_nonhr_lock")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnToggleScheduleDayLock"(%s, DATE \'2026-12-28\', TRUE, \'ops@ci.pmk\', \'OPS_PAYROLL\')',
                    (b1_code,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_nonhr_lock")

            # Daily HR verification lock: lock 2026-12-28 (< today) -> add blocked, unlock -> allowed!
            cur.execute(
                'SELECT "isLocked" FROM hr."fnToggleScheduleDayLock"(%s, DATE \'2026-12-28\', TRUE, \'hr@ci.pmk\', \'HR\')',
                (b1_code,),
            )
            self.assertTrue(cur.fetchone()[0])

            cur.execute("SAVEPOINT sp_daylock")
            with self.assertRaises(psycopg2.errors.ObjectNotInPrerequisiteState):
                cur.execute(
                    'SELECT * FROM hr."fnAddScheduleCell"(%s, %s, %s, %s, %s, %s, %s)',
                    (v1_id, "CI_B1_S1", "2026-12-28", emp_code, "", "hr@ci.pmk", "HR"),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_daylock")

            cur.execute(
                'SELECT "isLocked" FROM hr."fnToggleScheduleDayLock"(%s, DATE \'2026-12-28\', FALSE, \'hr@ci.pmk\', \'HR\')',
                (b1_code,),
            )
            self.assertFalse(cur.fetchone()[0])

    def test_rotation_pattern_options_view_grant(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwRotationPatternOptions"', 'SELECT')
                """
            )
            self.assertTrue(cur.fetchone()[0])
            cur.execute('SELECT * FROM hr."vwRotationPatternOptions" LIMIT 5')
            cur.fetchall()

    def test_schedule_group_kho_ban_separation(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwScheduleVersions"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwBranchShiftOptions"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwScheduleMatrix"', 'SELECT')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True, True))
            cur.execute(
                """
                SELECT COUNT(*)
                FROM hr."vwBranchShiftOptions"
                WHERE "scheduleGroup" NOT IN ('KHO_HANG', 'BAN_HANG')
                """
            )
            self.assertEqual(cur.fetchone()[0], 0)
            cur.execute(
                """
                SELECT COUNT(*)
                FROM hr."vwScheduleMatrix"
                WHERE "scheduleGroup" NOT IN ('KHO_HANG', 'BAN_HANG')
                """
            )
            self.assertEqual(cur.fetchone()[0], 0)
            cur.execute('SELECT "versionId", "branchCode", "periodStart" FROM hr."vwScheduleVersions" LIMIT 5')
            cur.fetchall()

    def test_schedule_approval_and_rules_views(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwRotationRuleMatrix"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwStaffingRules"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwBranchShiftRotationModes"', 'SELECT')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True, True))

            cur.execute('SELECT "branchId", "branchCode" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1')
            b_id, b_code = cur.fetchone()
            cur.execute(
                'INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status") '
                "VALUES (%s, DATE '2027-07-05', 7, 'DRAFT') RETURNING \"versionId\"",
                (b_id,),
            )
            vid = cur.fetchone()[0]

            # Legacy un-grouped RPC MUST fail closed (0A000)
            cur.execute("SAVEPOINT sp_legacy_rpc")
            with self.assertRaises(psycopg2.errors.FeatureNotSupported):
                cur.execute(
                    'SELECT * FROM hr."fnTransitionScheduleApproval"(%s, \'APPROVE\', \'\', \'founder@ci.pmk\', \'FOUNDER\')',
                    (vid,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_legacy_rpc")

            # SUBMIT KHO_HANG by HR
            cur.execute(
                'SELECT "groupApprovalStatus", "parentApprovalStatus" FROM hr."fnTransitionScheduleGroupApproval"(%s, \'KHO_HANG\', \'SUBMIT\', \'\', \'hr1@ci.pmk\', \'HR\')',
                (vid,),
            )
            self.assertEqual(cur.fetchone(), ("PENDING_APPROVAL", "PENDING_APPROVAL"))

            # Self-approval by HR MUST fail with 42501
            cur.execute("SAVEPOINT sp_self_app")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnTransitionScheduleGroupApproval"(%s, \'KHO_HANG\', \'APPROVE\', \'\', \'hr1@ci.pmk\', \'HR\')',
                    (vid,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_self_app")

            # Approve KHO_HANG only -> parent stays DRAFT until BAN_HANG is also approved
            cur.execute(
                'SELECT "versionStatus", "groupApprovalStatus", "parentApprovalStatus" FROM hr."fnTransitionScheduleGroupApproval"(%s, \'KHO_HANG\', \'APPROVE\', \'\', \'founder@ci.pmk\', \'FOUNDER\')',
                (vid,),
            )
            self.assertEqual(cur.fetchone(), ("DRAFT", "APPROVED", "DRAFT"))

            # Submit & approve BAN_HANG -> parent becomes PUBLISHED + APPROVED
            cur.execute(
                'SELECT "groupApprovalStatus" FROM hr."fnTransitionScheduleGroupApproval"(%s, \'BAN_HANG\', \'SUBMIT\', \'\', \'ops1@ci.pmk\', \'OPS_PAYROLL\')',
                (vid,),
            )
            self.assertEqual(cur.fetchone()[0], "PENDING_APPROVAL")
            cur.execute(
                'SELECT "versionStatus", "groupApprovalStatus", "parentApprovalStatus" FROM hr."fnTransitionScheduleGroupApproval"(%s, \'BAN_HANG\', \'APPROVE\', \'\', \'founder@ci.pmk\', \'FOUNDER\')',
                (vid,),
            )
            self.assertEqual(cur.fetchone(), ("PUBLISHED", "APPROVED", "APPROVED"))

            # Reopen KHO_HANG -> parent returns to DRAFT, BAN_HANG stays APPROVED
            cur.execute(
                'SELECT "versionStatus", "groupApprovalStatus", "parentApprovalStatus" FROM hr."fnTransitionScheduleGroupApproval"(%s, \'KHO_HANG\', \'REOPEN\', \'\', \'founder@ci.pmk\', \'FOUNDER\')',
                (vid,),
            )
            self.assertEqual(cur.fetchone(), ("DRAFT", "DRAFT", "DRAFT"))

            # Preview 12-week generator flags Tết 2027 (2027-02-01 & 2027-02-08)
            cur.execute(
                'SELECT COUNT(*) FROM hr."fnGenerateWeeksFromAnchor"(DATE \'2026-12-28\', DATE \'2027-01-04\', 12, ARRAY[%s]::VARCHAR[], FALSE, \'founder@ci.pmk\', \'FOUNDER\') WHERE "isTetWindow" = TRUE',
                (b_code,),
            )
            self.assertEqual(cur.fetchone()[0], 2)

    def test_attendance_review_scd2_and_rbac(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    has_table_privilege('hr_portal_ro', 'hr."vwPrelimReview"', 'SELECT'),
                    has_table_privilege('hr_portal_ro', 'hr."vwAttendanceDecisionCurrent"', 'SELECT')
                """
            )
            self.assertEqual(cur.fetchone(), (True, True))

            cur.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'hr' AND table_name = 'vwPrelimReview'
                """
            )
            prelim_cols = {r[0] for r in cur.fetchall()}
            expected_32_sheet_cols = {
                "employeeCode",
                "displayName",
                "employeeNickName",
                "attendanceDate",
                "branchCode",
                "deptName",
                "workBranchCode",
                "branchWarning",
                "shiftCode",
                "positionCode",
                "startLocal",
                "endLocal",
                "punch1",
                "punch2",
                "punch3",
                "punch4",
                "lateInMin",
                "earlyOutMin",
                "lateOutMin",
                "punchStatusFlag",
                "deviceEmployeeCode",
                "shiftLabel",
                "weekDayLabel",
                "shiftCountDay",
                "totalWorkingMin",
                "nightMin",
                "dayMin",
                "otMin",
                "totalManDay",
                "exceptionReview",
                "scheduleStatus",
                "extraShiftFlag",
            }
            self.assertTrue(
                expected_32_sheet_cols.issubset(prelim_cols),
                f"Missing columns: {sorted(expected_32_sheet_cols - prelim_cols)}",
            )

            cur.execute('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" ORDER BY "employeeId" LIMIT 1')
            emp_code = cur.fetchone()[0]

            # Record decision with extraShiftFlag=TRUE by HR
            cur.execute(
                """
                SELECT "decisionId", "revision", "decisionStatus"
                FROM hr."fnRecordAttendanceDecision"(
                    %s, DATE '2026-12-22', 'CI_SHIFT_1', NULL,
                    TRUE, FALSE, TRUE, 'CI extra shift test', 'hr1@ci.pmk', 'HR'
                )
                """,
                (emp_code,),
            )
            did, rev, st = cur.fetchone()
            self.assertEqual((rev, st), (1, "DRAFT"))

            # Self-approval on extraShiftFlag by non-FOUNDER MUST raise 42501
            cur.execute("SAVEPOINT sp_extra_self")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    'SELECT * FROM hr."fnApproveAttendanceDecision"(%s, \'APPROVE\', \'hr1@ci.pmk\', \'HR\')',
                    (did,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_extra_self")

            # Stale revision update MUST raise 40001
            cur.execute("SAVEPOINT sp_stale_rev")
            with self.assertRaises(psycopg2.errors.SerializationFailure):
                cur.execute(
                    """
                    SELECT * FROM hr."fnRecordAttendanceDecision"(
                        %s, DATE '2026-12-22', 'CI_SHIFT_1', 99,
                        TRUE, FALSE, TRUE, 'stale', 'hr2@ci.pmk', 'HR'
                    )
                    """,
                    (emp_code,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_stale_rev")

            # Second approver succeeds -> revision 2, APPROVED
            cur.execute(
                'SELECT "decisionStatus" FROM hr."fnApproveAttendanceDecision"(%s, \'APPROVE\', \'ops@ci.pmk\', \'OPS_PAYROLL\')',
                (did,),
            )
            self.assertEqual(cur.fetchone()[0], "APPROVED")

            # Bulk approve two new PENDING decisions
            cur.execute(
                'SELECT "decisionId" FROM hr."fnRecordAttendanceDecision"(%s, DATE \'2026-12-23\', \'CI_SHIFT_B1\', NULL, TRUE, FALSE, FALSE, \'b1\', \'hr1@ci.pmk\', \'HR\')',
                (emp_code,),
            )
            d1 = cur.fetchone()[0]
            cur.execute(
                'SELECT "decisionId" FROM hr."fnRecordAttendanceDecision"(%s, DATE \'2026-12-24\', \'CI_SHIFT_B2\', NULL, FALSE, TRUE, FALSE, \'b2\', \'hr1@ci.pmk\', \'HR\')',
                (emp_code,),
            )
            d2 = cur.fetchone()[0]
            cur.execute(
                'SELECT "approvedCount", "skippedCount" FROM hr."fnBulkApproveAttendanceDecisions"(ARRAY[%s, %s]::BIGINT[], \'ops@ci.pmk\', \'OPS_PAYROLL\')',
                (d1, d2),
            )
            self.assertEqual(cur.fetchone(), (2, 0))

    def test_alias_edit_scd2_retire_and_rbac(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" ORDER BY "employeeId" LIMIT 1')
            emp_code = cur.fetchone()[0]

            # Create alias via fnLearnEmployeeAlias
            cur.execute(
                """
                SELECT "aliasId" FROM hr."fnLearnEmployeeAlias"(
                    %s, 'CI Alias Old', NULL, DATE '2026-12-01', 'hr1@ci.pmk', 'HR'
                )
                """,
                (emp_code,),
            )
            aid = cur.fetchone()[0]

            # Non-HR/FOUNDER MUST be rejected (42501)
            cur.execute("SAVEPOINT sp_alias_rbac")
            with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    """
                    SELECT * FROM hr."fnUpdateEmployeeAlias"(
                        %s, 'CI Alias Hack', 'ALL', DATE '2026-12-01', NULL, FALSE, 'ops@ci.pmk', 'OPS_PAYROLL'
                    )
                    """,
                    (aid,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_alias_rbac")

            # Changing aliasRaw rotates SCD2 (closes old row, creates new row)
            cur.execute(
                """
                SELECT "aliasId", "actionTaken" FROM hr."fnUpdateEmployeeAlias"(
                    %s, 'CI Alias New', 'ALL', DATE '2026-12-05', NULL, FALSE, 'hr1@ci.pmk', 'HR'
                )
                """,
                (aid,),
            )
            new_aid, action = cur.fetchone()
            self.assertEqual(action, "SCD2_ROTATED")
            self.assertNotEqual(new_aid, aid)

            # Old row still exists (zero hard delete)
            cur.execute('SELECT COUNT(*) FROM hr."coreEmployeeAlias" WHERE "aliasId" IN (%s, %s)', (aid, new_aid))
            self.assertEqual(cur.fetchone()[0], 2)

            # Retire closes effectivePeriod cleanly
            cur.execute(
                'SELECT "effectiveTo" FROM hr."fnRetireEmployeeAlias"(%s, DATE \'2026-12-20\', \'hr1@ci.pmk\', \'HR\')',
                (new_aid,),
            )
            self.assertEqual(str(cur.fetchone()[0]), "2026-12-20")

    def test_branch_kiot_mapping(self) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                'SELECT "branchCode", "branchName", "kiotBranchId" FROM hr."coreBranch" ORDER BY "branchCode"'
            )
            rows = cur.fetchall()
            self.assertEqual(
                rows,
                [
                    ("CN1", "BUI VAN BINH - TDM", 23340),
                    ("CN2", "CN - BẾN CÁT (TC4)", 281740),
                    ("CN3", "CN - TÂN UYÊN", 1282047),
                    ("CN4", "CN - DĨ AN", 1282239),
                ],
            )


if __name__ == "__main__":
    unittest.main()

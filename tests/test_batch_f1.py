"""Regression tests for Batch F1 (M3-17 P0 team scope on /adjustments, M3-18 P0 fnShiftKey joins)."""

from __future__ import annotations

import datetime
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg2
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db import _team_scope_clause, fetch_adjustment_history, fetch_adjustments
from app.main import app, get_engine


def _connect_pg():
    pg_url = os.getenv("TEST_PG_URL")
    if pg_url:
        return psycopg2.connect(pg_url, connect_timeout=2)
    return psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)


class BatchF1UnitTests(unittest.TestCase):
    def test_m3_17_team_scope_clause_fail_closed(self) -> None:
        self.assertEqual(_team_scope_clause("a", None), (None, None))
        sql, val = _team_scope_clause("a", "kho_hang")
        self.assertEqual(val, "KHO_HANG")
        assert sql is not None
        self.assertIn("EXISTS", sql)
        self.assertIn("NOT EXISTS", sql)
        self.assertIn('hr."vwPrelimReview"', sql)
        self.assertIn("fnShiftKey", sql)
        for bad in ("", "UNSCHEDULED", "ALL", "HR", "INVALID"):
            with self.assertRaises(ValueError):
                _team_scope_clause("a", bad)

    def test_m3_17_adjustments_route_passes_forced_team_scope(self) -> None:
        settings = Settings(
            dev_user_email="kho@pmk.local",
            dev_user_role="APPROVER_KHO_HANG",
            allow_local_dev_writes=False,
        )
        fake_engine = MagicMock()
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_engine] = lambda: fake_engine
        try:
            with (
                patch("app.main.fetch_adjustments", return_value=[]) as mock_adj,
                patch("app.main.fetch_adjustment_history", return_value=[]) as mock_hist,
            ):
                client = TestClient(app)
                resp = client.get("/adjustments")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(mock_adj.call_args.kwargs["schedule_group"], "KHO_HANG")
            self.assertEqual(mock_hist.call_args.kwargs["schedule_group"], "KHO_HANG")
        finally:
            app.dependency_overrides.clear()

    def test_m3_17_fetch_helpers_inject_team_scope_sql(self) -> None:
        for fn in (fetch_adjustments, fetch_adjustment_history):
            mock_engine = MagicMock()
            mock_conn = mock_engine.connect.return_value.__enter__.return_value
            mock_conn.execute.return_value.mappings.return_value.all.return_value = []
            fn(mock_engine, schedule_group="BAN_HANG")
            executed_sql = str(mock_conn.execute.call_args.args[0])
            executed_params = mock_conn.execute.call_args.args[1]
            self.assertIn("NOT EXISTS", executed_sql)
            self.assertEqual(executed_params["schedule_group"], "BAN_HANG")

    def test_m3_18_migration_090_and_view_use_fnshiftkey(self) -> None:
        root = Path(__file__).resolve().parent.parent
        view_sql = (root / "db/views/vwPrelimReview.sql").read_text(encoding="utf-8")
        mig_sql = (root / "db/migrations/090_prelim_auto_include_mita_days.sql").read_text(encoding="utf-8")
        expected_bs = 'bs."shiftKey" = hr."fnShiftKey"(t."shiftCode"::text)'
        expected_d = 'hr."fnShiftKey"(d_1."shiftCode"::text) = hr."fnShiftKey"(t."shiftCode"::text)'
        expected_order = 'ORDER BY CASE WHEN d_1."status"::text = \'APPROVED\'::text THEN 0 ELSE 1 END, d_1."decisionId" DESC'
        self.assertIn(expected_bs, view_sql)
        self.assertIn(expected_d, view_sql)
        self.assertIn(expected_order, view_sql)
        self.assertIn(expected_bs, mig_sql)
        self.assertIn(expected_d, mig_sql)
        self.assertIn(expected_order, mig_sql)


class BatchF1LivePgTests(unittest.TestCase):
    def test_m3_18_live_pg_recovers_cd_unicode_ascii_mismatch(self) -> None:
        try:
            conn = _connect_pg()
        except psycopg2.OperationalError as exc:
            if os.getenv("REQUIRE_LIVE_PG") == "1":
                raise
            self.skipTest(f"Local PG 18 not reachable: {exc}")
        try:
            with conn.cursor() as cur:
                # Deterministic rolled-back fixture: template uses ASCII 'CD', branchShift & decision use 'CĐ'.
                cur.execute('SELECT "branchId" FROM hr."coreBranch" WHERE "branchCode" = \'CN1\' LIMIT 1;')
                row = cur.fetchone()
                if not row:
                    self.skipTest("Seed branch CN1 missing.")
                branch_id = int(row[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreEmployee" ("employeeCode", "displayName", "deviceEmployeeCode", "branchId", "validPeriod")
                    VALUES ('DEMO_F1_CD', 'Demo F1', '999881', %s, tstzrange(now() - interval '30 days', NULL, '[)'))
                    RETURNING "employeeId";
                    """,
                    (branch_id,),
                )
                emp_id = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftTemplate" ("shiftCode", "startLocal", "durationMin", "expectedPunches", "versionNo", "effectiveStatus", "effectivePeriod")
                    VALUES ('CN1_F1_CD', '08:00', 480, 2, 1, 'ACTIVE', daterange('2026-01-01', NULL, '[)'))
                    RETURNING "templateId";
                    """
                )
                tpl_id = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "scheduleGroup", "rowHash", "validPeriod")
                    VALUES (%s, 'CN1_F1_CĐ', 'KHO_HANG', repeat('a', 64), tstzrange(now() - interval '30 days', NULL, '[)'));
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2026-12-21', 'PUBLISHED', 7)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus", "approvedBy", "approvedDate")
                    VALUES (%s, 'KHO_HANG', 'APPROVED', 'founder@test.local', now());
                    """,
                    (vid,),
                )
                att_date = datetime.date(2026, 12, 22)
                cur.execute(
                    """
                    INSERT INTO hr."coreScheduleDayLock" ("branchId", "attendanceDate", "isLocked", "lockedBy", "lockedDate")
                    VALUES (%s, %s, TRUE, 'hr@test.local', now())
                    ON CONFLICT ("branchId", "attendanceDate") DO UPDATE SET "isLocked" = TRUE;
                    """,
                    (branch_id, att_date),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftAssignment" ("versionId", "templateId", "employeeId", "attendanceDate", "period", "restBlock")
                    VALUES (
                        %s, %s, %s, %s,
                        tstzrange('2026-12-22 08:00+07', '2026-12-22 16:00+07', '[)'),
                        tstzrange('2026-12-22 16:00+07', '2026-12-23 00:00+07', '[)')
                    );
                    """,
                    (vid, tpl_id, emp_id, att_date),
                )
                # Seed BOTH an older 'CD' decision and a newer 'CĐ' decision to prove no fan-out duplication.
                cur.execute(
                    """
                    INSERT INTO hr."coreAttendanceReviewDecision" (
                        "employeeId", "attendanceDate", "shiftCode", "status",
                        "reviewedBy", "reviewedRole"
                    )
                    VALUES (%s, %s, 'CN1_F1_CD', 'PENDING', 'hr@test.local', 'HR');
                    """,
                    (emp_id, att_date),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreAttendanceReviewDecision" (
                        "employeeId", "attendanceDate", "shiftCode", "status",
                        "reviewedBy", "reviewedRole", "approvedBy", "approvedRole"
                    )
                    VALUES (%s, %s, 'CN1_F1_CĐ', 'APPROVED', 'hr@test.local', 'HR', 'kho@test.local', 'APPROVER_KHO_HANG');
                    """,
                    (emp_id, att_date),
                )
                cur.execute(
                    """
                    SELECT "shiftCode", "scheduleGroup", "decisionStatus"
                    FROM hr."vwPrelimReview"
                    WHERE "employeeCode" = 'DEMO_F1_CD' AND "attendanceDate" = %s;
                    """,
                    (att_date,),
                )
                found = cur.fetchall()
                self.assertEqual(len(found), 1, f"Expected 1 recovered row (no fan-out), got {found}")
                self.assertEqual(found[0][1], "KHO_HANG")
                self.assertEqual(found[0][2], "APPROVED")
            conn.rollback()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

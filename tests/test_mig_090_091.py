"""Standalone regression tests for migrations 090 and 091 (no dependency on app.db changes)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

ROOT = Path(__file__).resolve().parents[1]
RO_URL = os.environ.get(
    "HR_PORTAL_TEST_PG_URL",
    "postgresql+psycopg2://hr_portal_ro@127.0.0.1:5436/pmk_hr_local",
)
RW_URL = os.environ.get(
    "HR_PORTAL_TEST_PG_RW_URL",
    "postgresql+psycopg2://hr_portal_rw@127.0.0.1:5436/pmk_hr_local",
)


class Migration090And091Tests(unittest.TestCase):
    def test_migration_090_matches_canonical_view_and_uses_fnshiftkey(self) -> None:
        mig_090 = (ROOT / "db/migrations/090_prelim_auto_include_mita_days.sql").read_text(encoding="utf-8")
        view_sql = (ROOT / "db/views/vwPrelimReview.sql").read_text(encoding="utf-8")
        self.assertIn(view_sql.strip(), mig_090)
        self.assertIn('bs."shiftKey" = hr."fnShiftKey"(t."shiftCode"::text)', mig_090)
        self.assertIn('ORDER BY CASE WHEN d_1."status"::text = \'APPROVED\'::text THEN 0 ELSE 1 END, d_1."decisionId" DESC', mig_090)
        self.assertIn('OR pa."employeeCode" IS NOT NULL', mig_090)

    def test_migration_091_uses_iso_advisory_lock_and_sorted_bulk_ids(self) -> None:
        mig_091 = (ROOT / "db/migrations/091_fix_fn_record_decision_fnshiftkey.sql").read_text(encoding="utf-8")
        self.assertEqual(mig_091.count("pg_advisory_xact_lock("), 3)
        self.assertEqual(mig_091.count("to_char("), 4)
        self.assertIn("YYYY-MM-DD", mig_091)
        self.assertIn('ORDER BY d_ord."lockKey", d_ord."decisionId"', mig_091)
        self.assertIn("IF v_email = '' THEN", mig_091)

    def test_live_pg_091_blocks_cross_variant_draft_shadow_and_revoke(self) -> None:
        if os.environ.get("REQUIRE_LIVE_PG") != "1":
            self.skipTest("Requires live PG18")
        ro_eng = create_engine(RO_URL, future=True)
        with ro_eng.connect() as rconn:
            emp_row = rconn.execute(
                text('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" ORDER BY "employeeCode" LIMIT 1')
            ).first()
        self.assertIsNotNone(emp_row)
        emp = str(emp_row[0])

        rw_eng = create_engine(RW_URL, future=True)
        with rw_eng.connect() as conn:
            tx = conn.begin()
            try:
                rec = conn.execute(
                    text(
                        """
                        SELECT * FROM hr."fnRecordAttendanceDecision"(
                            :emp, DATE '2028-03-08', 'CN3_KHO_CĐ', NULL,
                            FALSE, FALSE, FALSE, 'seed approved', 'hr@pmkfoods.local', 'HR'
                        )
                        """
                    ),
                    {"emp": emp},
                ).mappings().one()
                app_row = conn.execute(
                    text(
                        """
                        SELECT * FROM hr."fnApproveAttendanceDecision"(
                            :did, 'APPROVE', 'founder@pmkfoods.local', 'FOUNDER'
                        )
                        """
                    ),
                    {"did": int(rec["decisionId"])},
                ).mappings().one()

                # Blank email MUST raise SQLSTATE 22023 inside its own SAVEPOINT.
                with self.assertRaises(DBAPIError) as ctx_email:
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                """
                                SELECT * FROM hr."fnApproveAttendanceDecision"(
                                    :did, 'REVOKE', '   ', 'FOUNDER'
                                )
                                """
                            ),
                            {"did": int(app_row["decisionId"])},
                        )
                self.assertEqual(getattr(ctx_email.exception.orig, "pgcode", None), "22023")

                # Recording a DRAFT using the alternate spelling CD MUST raise SQLSTATE 55000 (not 25P02).
                with self.assertRaises(DBAPIError) as ctx_shadow:
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                """
                                SELECT * FROM hr."fnRecordAttendanceDecision"(
                                    :emp, DATE '2028-03-08', 'CN3_KHO_CD', NULL,
                                    TRUE, FALSE, FALSE, 'shadow attempt', 'hr@pmkfoods.local', 'HR'
                                )
                                """
                            ),
                            {"emp": emp},
                        )
                self.assertEqual(getattr(ctx_shadow.exception.orig, "pgcode", None), "55000")
            finally:
                tx.rollback()


if __name__ == "__main__":
    unittest.main()

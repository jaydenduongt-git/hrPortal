"""Regression test for Migration 083 (drop duplicate index, index coreShiftAssignment.workBranchId)."""
from __future__ import annotations

import unittest
from pathlib import Path

import psycopg2


class Migration083IndexCleanupTests(unittest.TestCase):
    def test_migration_083_applies_idempotently_and_matches_live_pg(self) -> None:
        mig_path = Path(__file__).resolve().parent.parent / "db/migrations/083_drop_duplicate_idx_and_index_fk.sql"
        sql = mig_path.read_text(encoding="utf-8")
        self.assertIn('DROP INDEX IF EXISTS hr."idxCoreAttendanceReviewActive";', sql)
        self.assertIn('CREATE INDEX IF NOT EXISTS "idxCoreShiftAssignmentWorkBranch"', sql)

        try:
            conn = psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)
        except psycopg2.OperationalError as exc:
            self.skipTest(f"Local PG 18 not reachable: {exc}")
        try:
            body_sql = sql.replace("BEGIN;", "").replace("COMMIT;", "")
            with conn.cursor() as cur:
                cur.execute(body_sql)
                cur.execute(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'hr' "
                    "AND indexname IN ('idxCoreAttendanceReviewActive', 'uxAttendanceReviewDecisionActive', 'idxCoreShiftAssignmentWorkBranch')"
                )
                found = {r[0] for r in cur.fetchall()}
            conn.rollback()
            self.assertNotIn("idxCoreAttendanceReviewActive", found)
            self.assertIn("uxAttendanceReviewDecisionActive", found)
            self.assertIn("idxCoreShiftAssignmentWorkBranch", found)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

"""Tests for Batch C1 (decoupled SESSION_SECRET, Migration 081 checksum components + date range)."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.auth import PortalUser, make_session_token, parse_session_token
from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]


class BatchC1SecurityTests(unittest.TestCase):
    def test_session_secret_decoupled_from_csrf_secret(self) -> None:
        s1 = Settings(csrf_secret="csrf-aaa", session_secret="sess-111")
        s_same_csrf_diff_sess = Settings(csrf_secret="csrf-aaa", session_secret="sess-222")
        s_diff_csrf_same_sess = Settings(csrf_secret="csrf-bbb", session_secret="sess-111")
        user = PortalUser(email="hr@pmk.local", role_code="HR", auth_source="PIN")

        tok = make_session_token(user, s1)
        self.assertIsNotNone(parse_session_token(tok, s1))
        # Changing SESSION_SECRET invalidates token even when CSRF_SECRET matches
        self.assertIsNone(parse_session_token(tok, s_same_csrf_diff_sess))
        # Rotating CSRF_SECRET does NOT invalidate active session tokens
        self.assertIsNotNone(parse_session_token(tok, s_diff_csrf_same_sess))

    def test_iap_mode_requires_session_secret(self) -> None:
        s = Settings(
            auth_mode="iap",
            app_env="prod",
            iap_expected_audience="https://example.com",
            csrf_secret="csrf-prod",
            session_secret="",
        )
        with self.assertRaisesRegex(RuntimeError, "SESSION_SECRET"):
            s.validate_startup_security()

    def test_migration_081_includes_bucket_columns_and_sargable_range(self) -> None:
        sql = (
            ROOT / "db/migrations/081_checksum_components_and_daterange.sql"
        ).read_text(encoding="utf-8")
        for col in ('p."dayMin"', 'p."nightMin"', 'p."otMin"', 'p."totalWorkingMin"', 'p."totalManDay"'):
            self.assertIn(col, sql)
        self.assertIn('p."attendanceDate" >= v_month', sql)
        self.assertIn('p."attendanceDate" < v_next_mo', sql)
        self.assertIn("OWNER TO hr_adjust_owner", sql)
        self.assertIn("REVOKE ALL ON FUNCTION", sql)


if __name__ == "__main__":
    unittest.main()

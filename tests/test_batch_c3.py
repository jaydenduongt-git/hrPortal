"""Tests for Batch C3 (team_scope_group SSOT, export.csv scoping, unused import cleanup)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.auth import PortalUser, get_current_user, team_scope_group
from app.db import get_engine
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]


class BatchC3Tests(unittest.TestCase):
    def test_team_scope_group_returns_forced_team(self) -> None:
        self.assertEqual(
            team_scope_group(PortalUser(email="bh@pmk.local", role_code="APPROVER_BAN_HANG", auth_source="PIN")),
            "BAN_HANG",
        )
        self.assertEqual(
            team_scope_group(PortalUser(email="kh@pmk.local", role_code="APPROVER_KHO_HANG", auth_source="PIN")),
            "KHO_HANG",
        )
        for role in ("FOUNDER", "HR", "OPS_PAYROLL", "AUDITOR", "EMPLOYEE"):
            self.assertIsNone(
                team_scope_group(PortalUser(email="x@pmk.local", role_code=role, auth_source="PIN"))  # type: ignore[arg-type]
            )

    def test_main_removed_dead_drive_import_symbols(self) -> None:
        src = (ROOT / "app/main.py").read_text(encoding="utf-8")
        for sym in (
            "fetch_existing_schedule_slots",
            "fetch_existing_schedule_emp_keys",
            "fetch_schedule_version_id_for_date",
            "record_excel_import_batch",
            "upsert_unresolved_schedule_employee",
            "clear_schedule_version_for_scratch",
            "clear_pending_unresolved_for_version",
            "clear_schedule_slot_for_replace",
        ):
            self.assertNotIn(sym, src)

    def test_prelim_export_csv_forces_team_scope_for_approver(self) -> None:
        app = create_app()
        app.dependency_overrides[get_current_user] = lambda: PortalUser(
            email="bh@pmk.local", role_code="APPROVER_BAN_HANG", auth_source="PIN"
        )
        app.dependency_overrides[get_engine] = lambda: mock.MagicMock()
        client = TestClient(app)
        with mock.patch("app.main.fetch_prelim_review", return_value={"rows": []}) as mocked:
            resp = client.get("/duyet-cong/so-bo/export.csv?group=ALL")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mocked.call_args.kwargs["group"], "BAN_HANG")


if __name__ == "__main__":
    unittest.main()

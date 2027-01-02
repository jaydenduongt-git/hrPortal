"""Regression tests for Batch F3 (M3-19, M3-20, M3-21, M3-28, M3-29, M3-38)."""

from __future__ import annotations

import io
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.drive_import import map_branch_label, match_rows_against_aliases
from app.main import app, get_engine


class BatchF3Tests(unittest.TestCase):
    def test_m3_19_map_branch_label_does_not_match_cn10_to_cn1(self) -> None:
        self.assertEqual(map_branch_label("CN1"), "CN1")
        self.assertEqual(map_branch_label("CN1 · BVB"), "CN1")
        self.assertEqual(map_branch_label("Chi nhánh CN1 BVB"), "CN1")
        self.assertEqual(map_branch_label("CN4 · DĨ AN"), "CN4")
        self.assertIsNone(map_branch_label("CN10"))
        self.assertIsNone(map_branch_label("Chi nhánh CN10"))

    def test_m3_20_ambiguous_alias_respects_alias_branch_and_stays_unresolved(self) -> None:
        aliases = [
            {
                "aliasRaw": "A HÒA",
                "aliasKey": "A HÒA",
                "employeeCode": "E1",
                "displayName": "Nguyễn Văn A",
                "branchCode": "CN1",
                "employeeBranchCode": "CN1",
            },
            {
                "aliasRaw": "A HÒA",
                "aliasKey": "A HÒA",
                "employeeCode": "E2",
                "displayName": "Trần Văn B",
                "branchCode": "CN2",
                "employeeBranchCode": "CN2",
            },
        ]
        # Row at CN1 resolves to E1 (alias branch CN1); row at CN2 resolves to E2.
        matched_cn1, unres_cn1 = match_rows_against_aliases(
            [{"branchRaw": "CN1", "shiftCode": "CN1_DP_CD", "workDate": "2026-12-28", "employeeRaw": "A HÒA"}],
            aliases,
        )
        self.assertEqual(len(matched_cn1), 1)
        self.assertEqual(matched_cn1[0]["employeeCode"], "E1")
        self.assertEqual(matched_cn1[0]["homeBranchCode"], "CN1")
        self.assertEqual(unres_cn1, [])
        matched_cn2, unres_cn2 = match_rows_against_aliases(
            [{"branchRaw": "CN2", "shiftCode": "CN2_DP_CD", "workDate": "2026-12-28", "employeeRaw": "A HÒA"}],
            aliases,
        )
        self.assertEqual(len(matched_cn2), 1)
        self.assertEqual(matched_cn2[0]["employeeCode"], "E2")
        self.assertEqual(unres_cn2, [])
        # Same-branch duplicate alias must remain unresolved.
        dup_aliases = aliases + [{
            "aliasRaw": "A HÒA",
            "aliasKey": "A HÒA",
            "employeeCode": "E3",
            "displayName": "Lê Văn C",
            "branchCode": "CN1",
            "employeeBranchCode": "CN1",
        }]
        matched_dup, unres_dup = match_rows_against_aliases(
            [{"branchRaw": "CN1", "shiftCode": "CN1_DP_CD", "workDate": "2026-12-28", "employeeRaw": "A HÒA"}],
            dup_aliases,
        )
        self.assertEqual(matched_dup, [])
        self.assertEqual(len(unres_dup), 1)
        self.assertEqual(unres_dup[0]["reason"], "AMBIGUOUS")
        # Row at CN3 (no exact alias for CN3) must stay unresolved (never guess E1 or E2).
        matched_cn3, unres_cn3 = match_rows_against_aliases(
            [{"branchRaw": "CN3", "shiftCode": "CN3_DP_CD", "workDate": "2026-12-28", "employeeRaw": "A HÒA"}],
            aliases,
        )
        self.assertEqual(matched_cn3, [])
        self.assertEqual(len(unres_cn3), 1)
        self.assertEqual(unres_cn3[0]["reason"], "AMBIGUOUS")

    def test_m3_21_drive_import_does_not_fallback_when_explicit_week_given(self) -> None:
        import app.drive_import as di

        src = (Path(__file__).resolve().parent.parent / "app/drive_import.py").read_text(encoding="utf-8")
        self.assertIn("explicit_week = bool(tw)", src)
        self.assertIn("if not rows and tw is not None and not explicit_week:", src)
        self.assertTrue(callable(di.extract_drive_excel_rows))

    def test_m3_38_unresolved_dedups_cd_and_vietnamese_cd(self) -> None:
        matched, unresolved = match_rows_against_aliases(
            [
                {"branchRaw": "CN1", "shiftCode": "CN1_DP_CĐ", "workDate": "2026-12-28", "employeeRaw": "NGƯỜI MỚI"},
                {"branchRaw": "CN1", "shiftCode": "CN1_DP_CD", "workDate": "2026-12-28", "employeeRaw": "NGƯỜI MỚI"},
            ],
            [],
        )
        self.assertEqual(matched, [])
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["shiftCode"], "CN1_DP_CD")

    def test_m3_28_excel_tong_cong_reads_daily_hours_key(self) -> None:
        import io

        import openpyxl
        from fastapi.testclient import TestClient

        from app.config import Settings, get_settings
        from app.main import app, get_engine

        settings = Settings(dev_user_email="hr@pmk.local", dev_user_role="HR", allow_local_dev_writes=False)
        fake_engine = MagicMock()
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_engine] = lambda: fake_engine
        try:
            with (
                patch("app.main.fetch_employee_summary_page", return_value={"rows": [], "has_next": False}),
                patch("app.main.fetch_daily_attendance_page", return_value={"rows": [], "has_next": False}),
                patch("app.main.fetch_risk_queue_page", return_value={"rows": [], "has_next": False}),
                patch("app.main.fetch_brd_ssot_config", return_value={"auto_10h_codes": set(), "rules": []}),
                patch(
                    "app.main.fetch_tong_cong_matrix",
                    return_value={
                        "days": [1, 2],
                        "groups": [
                            {
                                "branchCode": "CN1",
                                "employees": [
                                    {
                                        "branchCode": "CN1",
                                        "employeeCode": "EMP001",
                                        "displayName": "Test User",
                                        "totalHours": 8.0,
                                        "totalManDay": 1.0,
                                        "dailyHours": {1: 8.0, 2: 0.0},
                                    }
                                ],
                            }
                        ],
                    },
                ),
            ):
                client = TestClient(app)
                resp = client.get("/export/phase1.xlsx")
            self.assertEqual(resp.status_code, 200)
            wb = openpyxl.load_workbook(io.BytesIO(resp.content))
            ws = wb["Tổng Công"]
            row = list(ws.iter_rows(min_row=2, max_row=2, values_only=True))[0]
            self.assertEqual(row[5], 8.0)
            self.assertEqual(row[6], 0.0)
        finally:
            app.dependency_overrides.clear()

    def test_m3_29_snapshot_does_not_recompute_zero_working_min(self) -> None:
        import datetime

        from app.db import fetch_employee_week_snapshot

        mock_engine = MagicMock()
        mock_conn = mock_engine.connect.return_value.__enter__.return_value
        mock_punch_zero = [
            {
                "attendanceDate": datetime.date(2026, 12, 22),
                "totalWorkingMin": 0,
                "punch1": "08:00",
                "punch2": "17:00",
                "lateInMin": 0,
            }
        ]
        mock_punch_none = [
            {
                "attendanceDate": datetime.date(2026, 12, 22),
                "totalWorkingMin": None,
                "punch1": "08:00",
                "punch2": "17:00",
                "lateInMin": 0,
            }
        ]
        # Verify explicit 0 stays 0.0h while None falls back to punch span (9.0h).
        for rows, expected_h in ((mock_punch_zero, 0.0), (mock_punch_none, 9.0)):
            r_sched = MagicMock()
            r_sched.mappings.return_value.all.return_value = []
            r_punch = MagicMock()
            r_punch.mappings.return_value.all.return_value = rows
            r_locks = MagicMock()
            r_locks.mappings.return_value.all.return_value = []
            r_open = MagicMock()
            r_open.mappings.return_value.first.return_value = None
            r_month = MagicMock()
            r_month.mappings.return_value.all.return_value = []
            r_month_punch = MagicMock()
            r_month_punch.mappings.return_value.all.return_value = []
            mock_conn.execute.side_effect = [r_sched, r_punch, r_locks, r_open, r_month, r_month_punch]
            snap = fetch_employee_week_snapshot(
                mock_engine,
                employee_code="EMP001",
                week_start=datetime.date(2026, 12, 21),
            )
            assert snap is not None
            self.assertEqual(snap["weekActual"]["hours"], expected_h)

    def test_m3_37_export_summary_paginates_past_first_page(self) -> None:
        from fastapi.testclient import TestClient

        from app.config import Settings, get_settings
        from app.main import app, get_engine

        settings = Settings(dev_user_email="hr@pmk.local", dev_user_role="HR", allow_local_dev_writes=False)
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        p1 = {
            "employeeCode": "E1", "displayName": "A", "branchCode": "CN1",
            "workdayCount": 1, "shiftCount": 1, "totalManDay": 1.0,
            "totalWorkingMin": 480, "dayMin": 480, "nightMin": 0, "otMin": 0, "exceptionCount": 0,
        }
        p2 = {**p1, "employeeCode": "E2"}
        try:
            with patch(
                "app.main.fetch_employee_summary_page",
                side_effect=[{"rows": [p1], "has_next": True}, {"rows": [p2], "has_next": False}],
            ) as mock_fn:
                client = TestClient(app)
                resp = client.get("/export/summary")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(mock_fn.call_count, 2)
            self.assertIn("E1", resp.text)
            self.assertIn("E2", resp.text)
        finally:
            app.dependency_overrides.clear()

    def test_m3_39_schedule_png_never_falls_back_to_display_name(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "app/schedule_png.py").read_text(encoding="utf-8")
        self.assertNotIn('c.get("displayName")', src)
        self.assertIn('c.get("employeeNickName") or c.get("cellLabel")', src)


if __name__ == "__main__":
    unittest.main()

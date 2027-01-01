"""Regression tests for Batch B redo (Migration 080 AUTO_10H, tong-cong truncated, Drive isolation)."""

from __future__ import annotations

import datetime
import io
import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from app.auth import PortalUser, get_current_user
from app.main import TEMPLATES, create_app
from payroll.engine import ShiftInput, calculate_shift_day

ROOT = Path(__file__).resolve().parents[1]

LOCAL_PG_URL = os.environ.get(
    "HR_PORTAL_TEST_PG_URL",
    "postgresql+psycopg2://hr_portal_ro@127.0.0.1:5436/pmk_hr_local",
)


class _DummyResp(io.BytesIO):
    def __enter__(self) -> _DummyResp:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class BatchBRegressionTests(unittest.TestCase):
    def test_auto_10h_engine_split_matches_migration_080(self) -> None:
        d = datetime.date(2026, 12, 28)
        punch = datetime.datetime(2026, 12, 28, 7, 30)
        res = calculate_shift_day(
            employee_code="PMK00018",
            attendance_date=d,
            shifts=[
                ShiftInput(
                    "TX_CA1",
                    datetime.datetime(2026, 12, 28, 7, 0),
                    datetime.datetime(2026, 12, 28, 17, 0),
                )
            ],
            raw_punches=[punch],
        )
        self.assertEqual(res.total_working_min, 600)
        self.assertEqual(res.day_min, 480)
        self.assertEqual(res.night_min, 0)
        self.assertEqual(res.ot_min, 120)
        self.assertEqual(res.man_day, Decimal("1.00"))

    def test_migration_080_has_locked_period_guard_and_matches_canonical_view(self) -> None:
        mig_080 = (
            ROOT / "db/migrations/080_fix_auto_10h_split_and_effective_date.sql"
        ).read_text(encoding="utf-8")
        mig_084 = (
            ROOT / "db/migrations/084_optimize_pref_alias_in_vw_prelim_review.sql"
        ).read_text(encoding="utf-8")
        view_sql = (ROOT / "db/views/vwPrelimReview.sql").read_text(encoding="utf-8")
        # Latest migration (084) carries the exact canonical view definition
        self.assertIn(view_sql.strip(), mig_084)
        self.assertIn("periodStatus", mig_080)
        self.assertIn("LOCKED", mig_080)
        self.assertNotIn("vwBrdEmployeeOverrideCurrent", view_sql)

    def test_tong_cong_template_renders_truncation_banner_conditionally(self) -> None:
        user = PortalUser(
            email="test@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        tpl = TEMPLATES.get_template("tong_cong.html")
        base_ctx = {
            "user": user,
            "all_years": [2026],
            "selected_year": 2026,
            "all_months": [12],
            "selected_month": 12,
            "all_branches": ["CN1"],
            "selected_branches": [],
            "q": "",
            "include_demo": False,
            "active_filters": [],
            "clear_url": "/tong-cong",
            "export_url": "",
            "csrf_token": "tok",
            "page_title": "Tổng công",
            "active_nav": "tong_cong",
            "breadcrumbs": [],
            "can_write": False,
            "auth_mode": "DEV_LOCAL",
            "nav_groups": [],
        }
        truncated_matrix = {
            "truncated": True,
            "days": [1],
            "groups": [],
            "grandTotal": {
                "employees": 0,
                "totalHours": 0.0,
                "dayHours": 0.0,
                "nightHours": 0.0,
                "otHours": 0.0,
                "totalManDay": Decimal("0.00"),
            },
        }
        html_trunc = tpl.render(**base_ctx, matrix=truncated_matrix)
        self.assertIn("5.000", html_trunc)
        html_ok = tpl.render(**base_ctx, matrix={**truncated_matrix, "truncated": False})
        self.assertNotIn("vượt giới hạn 5.000 dòng", html_ok)

    def test_drive_download_isolates_same_name_files_by_id(self) -> None:
        hr_root = str(ROOT / "hr-attendance")
        if hr_root not in sys.path:
            sys.path.insert(0, hr_root)
        try:
            from src import extractScheduleFromDriveExcel as drive_ex
        except ImportError as exc:
            self.skipTest(f"Optional Drive extractor deps unavailable: {exc}")
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir)
            with mock.patch("urllib.request.urlopen", side_effect=[_DummyResp(b"file-one"), _DummyResp(b"file-two")]):
                p1 = drive_ex.download_drive_excel(
                    {"id": "id_aaa", "name": "Lich.xlsx", "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
                    "tok",
                    dest_dir,
                )
                p2 = drive_ex.download_drive_excel(
                    {"id": "id_bbb", "name": "Lich.xlsx", "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
                    "tok",
                    dest_dir,
                )
            self.assertNotEqual(p1, p2)
            self.assertEqual(p1.read_bytes(), b"file-one")
            self.assertEqual(p2.read_bytes(), b"file-two")
            self.assertEqual(list(dest_dir.glob("*.part")), [])

    def test_drive_import_preview_empty_file_id_returns_banner(self) -> None:
        app = create_app()
        app.dependency_overrides[get_current_user] = lambda: PortalUser(
            email="hr@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        client = TestClient(app)
        with mock.patch("app.main.verify_csrf", return_value=None):
            resp = client.post("/api/lich/drive-import/preview", data={"file_id": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Vui lòng chọn một file", resp.text)

    def test_live_pg_auto_10h_and_contiguous_shifts(self) -> None:
        eng = create_engine(LOCAL_PG_URL, future=True)
        try:
            conn = eng.connect()
        except OperationalError as exc:
            eng.dispose()
            self.skipTest(f"Local PG18 unavailable: {exc}")
        try:
            with conn:
                for emp_code in ("PMK00018", "PMK00062"):
                    rows = conn.execute(
                        text(
                            """
                            SELECT
                                "attendanceDate",
                                SUM("totalWorkingMin"),
                                SUM("dayMin"),
                                SUM("nightMin"),
                                SUM("otMin"),
                                SUM("totalManDay")
                            FROM hr."vwPrelimReview"
                            WHERE "employeeCode" = :code AND "punchCount" >= 1
                            GROUP BY "attendanceDate"
                            ORDER BY "attendanceDate" DESC
                            LIMIT 5
                            """
                        ),
                        {"code": emp_code},
                    ).all()
                    self.assertTrue(rows, f"Expected live rows for {emp_code}")
                    for r in rows:
                        self.assertEqual(
                            (int(r[1]), int(r[2]), int(r[3]), int(r[4]), r[5]),
                            (600, 480, 0, 120, Decimal("1.00")),
                        )

                contig = conn.execute(
                    text(
                        """
                        SELECT "shiftCode", "totalWorkingMin", "dayMin", "otMin", "totalManDay"
                        FROM hr."vwPrelimReview"
                        WHERE "employeeCode" = 'PMK00157' AND "attendanceDate" = DATE '2026-12-28'
                        ORDER BY "startLocal"
                        """
                    )
                ).all()
                self.assertEqual(len(contig), 2)
                self.assertEqual((contig[0][1], contig[0][2], contig[0][3], contig[0][4]), (602, 602, 0, Decimal("1.00")))
                self.assertEqual((contig[1][1], contig[1][2], contig[1][3], contig[1][4]), (0, 0, 0, Decimal("0.00")))
        finally:
            eng.dispose()


if __name__ == "__main__":
    unittest.main()

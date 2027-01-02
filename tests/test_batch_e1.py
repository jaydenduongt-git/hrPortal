"""Regression tests for Batch E1 (Codex M3-02, M3-03, M3-04, M3-05, M3-11, M3-13)."""
from __future__ import annotations

import datetime
import unittest
from pathlib import Path
from unittest import mock

import psycopg2
from fastapi.testclient import TestClient

from app.auth import PortalUser, get_current_user, make_csrf_token, require_writes_enabled
from app.config import get_settings
import app.db as db
from app.db import commit_drive_excel_import_atomic, fetch_prelim_review
from app.main import create_app


class BatchE1Tests(unittest.TestCase):
    def test_m3_02_replace_draft_clears_and_inserts_in_same_savepoint(self) -> None:
        calls: list[str] = []
        nested_depth = 0
        clear_depth: int | None = None
        add_depth: int | None = None

        class _NestedCtx:
            def __enter__(self) -> None:
                nonlocal nested_depth
                nested_depth += 1
                calls.append("SAVEPOINT_ENTER")

            def __exit__(self, exc_type, exc, tb) -> bool:
                nonlocal nested_depth
                nested_depth -= 1
                calls.append("SAVEPOINT_ROLLBACK" if exc_type else "SAVEPOINT_RELEASE")
                return False

        class _FakeConn:
            def begin_nested(self) -> _NestedCtx:
                return _NestedCtx()

            def execute(self, stmt, params=None):
                nonlocal clear_depth, add_depth
                s = str(stmt)
                res = mock.MagicMock()
                if "fnClearScheduleSlotForReplace" in s:
                    clear_depth = nested_depth
                    calls.append("CLEAR")
                elif "fnAddScheduleCell" in s:
                    add_depth = nested_depth
                    calls.append("ADD")
                elif "fnRecordExcelImportBatch" in s:
                    res.scalar_one.return_value = 99
                    calls.append("BATCH")
                elif "coreSchedVersion" in s or "coreShiftAssignment" in s:
                    res.fetchall.return_value = []
                    res.all.return_value = []
                return res

        fake_conn = _FakeConn()
        fake_eng = mock.MagicMock()
        fake_eng.begin.return_value.__enter__.return_value = fake_conn

        with (
            mock.patch.object(db, "fetch_existing_schedule_emp_keys", return_value=set()),
            mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7),
        ):
            res = commit_drive_excel_import_atomic(
                mock.MagicMock(),
                fake_eng,
                drive_file_id="fid-1",
                drive_file_name="test.xlsx",
                drive_md5="abc",
                import_style="REPLACE_DRAFT",
                target_week=52,
                target_year=2026,
                matched=[
                    {
                        "branchCode": "CN1",
                        "attendanceDate": "2026-12-28",
                        "shiftCode": "CA1",
                        "employeeCode": "PMK00001",
                    }
                ],
                unresolved=[],
                actor_email="hr@pmk.vn",
                actor_role="HR",
                normalize_shift_fn=lambda s: s,
            )
        self.assertEqual(res["batch_id"], 99)
        self.assertEqual(clear_depth, 1)
        self.assertEqual(add_depth, 1)
        self.assertLess(calls.index("SAVEPOINT_ENTER"), calls.index("CLEAR"))
        self.assertLess(calls.index("CLEAR"), calls.index("ADD"))
        self.assertLess(calls.index("ADD"), calls.index("SAVEPOINT_RELEASE"))

    def test_m3_02_replace_draft_rolls_back_slot_when_second_employee_fails(self) -> None:
        from sqlalchemy.exc import DBAPIError

        events: list[str] = []
        add_calls = 0

        class _NestedCtx:
            def __enter__(self) -> None:
                events.append("SP_ENTER")

            def __exit__(self, exc_type, exc, tb) -> bool:
                events.append("SP_ROLLBACK" if exc_type else "SP_RELEASE")
                return False

        class _FakeConn:
            def begin_nested(self) -> _NestedCtx:
                return _NestedCtx()

            def execute(self, stmt, params=None):
                nonlocal add_calls
                s = str(stmt)
                res = mock.MagicMock()
                if "fnClearScheduleSlotForReplace" in s:
                    events.append("CLEAR")
                elif "fnAddScheduleCell" in s:
                    add_calls += 1
                    events.append(f"ADD_{add_calls}")
                    if add_calls == 2:
                        orig = Exception("constraint fail")
                        orig.pgcode = "23514"  # type: ignore[attr-defined]
                        raise DBAPIError("fail", {}, orig)
                elif "fnRecordExcelImportBatch" in s:
                    res.scalar_one.return_value = 100
                return res

        fake_eng = mock.MagicMock()
        fake_eng.begin.return_value.__enter__.return_value = _FakeConn()
        with (
            mock.patch.object(db, "fetch_existing_schedule_emp_keys", return_value=set()),
            mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7),
        ):
            res = commit_drive_excel_import_atomic(
                mock.MagicMock(),
                fake_eng,
                drive_file_id="fid-2",
                drive_file_name="test.xlsx",
                drive_md5="abc",
                import_style="REPLACE_DRAFT",
                target_week=52,
                target_year=2026,
                matched=[
                    {"branchCode": "CN1", "attendanceDate": "2026-12-28", "shiftCode": "CA1", "employeeCode": "PMK00001"},
                    {"branchCode": "CN1", "attendanceDate": "2026-12-28", "shiftCode": "CA1", "employeeCode": "PMK00002"},
                ],
                unresolved=[],
                actor_email="hr@pmk.vn",
                actor_role="HR",
                normalize_shift_fn=lambda s: s,
            )
        self.assertEqual(res["inserted"], 0)
        self.assertEqual(res["skipped"], 2)
        self.assertEqual(events, ["SP_ENTER", "CLEAR", "ADD_1", "ADD_2", "SP_ROLLBACK"])

    def test_m3_05_replace_scratch_reraises_on_cell_failure_to_rollback(self) -> None:
        from sqlalchemy.exc import DBAPIError

        class _NestedCtx:
            def __enter__(self) -> None:
                return None

            def __exit__(self, *_a) -> bool:
                return False

        class _FakeConn:
            def begin_nested(self) -> _NestedCtx:
                return _NestedCtx()

            def execute(self, stmt, params=None):
                if "fnAddScheduleCell" in str(stmt):
                    orig = Exception("locked")
                    orig.pgcode = "55000"  # type: ignore[attr-defined]
                    raise DBAPIError("locked", {}, orig)
                return mock.MagicMock()

        fake_eng = mock.MagicMock()
        fake_eng.begin.return_value.__enter__.return_value = _FakeConn()
        with (
            mock.patch.object(db, "fetch_existing_schedule_emp_keys", return_value=set()),
            mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7),
        ):
            with self.assertRaises(DBAPIError):
                commit_drive_excel_import_atomic(
                    mock.MagicMock(),
                    fake_eng,
                    drive_file_id="fid-3",
                    drive_file_name="test.xlsx",
                    drive_md5="abc",
                    import_style="REPLACE_SCRATCH",
                    target_week=52,
                    target_year=2026,
                    matched=[
                        {"branchCode": "CN1", "attendanceDate": "2026-12-28", "shiftCode": "CA1", "employeeCode": "PMK00001"}
                    ],
                    unresolved=[],
                    actor_email="hr@pmk.vn",
                    actor_role="HR",
                    normalize_shift_fn=lambda s: s,
                )

    def test_m3_03_and_04_block_unscheduled_cross_day_punch_and_normalize_shift(self) -> None:
        app = create_app()
        kho = PortalUser(email="kho@pmk.vn", role_code="APPROVER_KHO_HANG", auth_source="test", employee_code=None)
        app.dependency_overrides[get_current_user] = lambda: kho
        app.dependency_overrides[require_writes_enabled] = lambda: None
        csrf = make_csrf_token(kho, get_settings())

        with (
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={
                    "employee": {"employeeCode": "PMK00151", "displayName": "Test"},
                    "punches": [
                        {"punchId": 1001, "adjustmentKey": "sup-key-1", "pendingOrAppliedAction": "SUPPRESS"}
                    ],
                    "shifts": [],
                },
            ),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [{"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_CĐ", "scheduleGroup": "KHO_HANG"}],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG"}),
            mock.patch("app.main.get_write_engine") as mock_write_eng,
            mock.patch("app.main.propose_punch_adjustment") as mock_propose,
        ):
            with TestClient(app) as client:
                # UNSCHEDULED must be blocked for team approver
                r_unsched_get = client.get("/partials/duyet-cong/edit-modal?emp=PMK00151&date=2026-12-28&shift=UNSCHEDULED")
                self.assertEqual(r_unsched_get.status_code, 403)
                r_unsched_post = client.post(
                    "/api/duyet-cong/edit-modal-save",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "PMK00151",
                        "attendance_date": "2026-12-28",
                        "shift_code": "UNSCHEDULED",
                        "add_punch_time": "15:10",
                    },
                )
                self.assertEqual(r_unsched_post.status_code, 403)
                # Foreign/cross-day punchId 9999 must be blocked even on valid shift (normalized CĐ vs CD)
                r_foreign = client.post(
                    "/api/duyet-cong/edit-modal-save",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "PMK00151",
                        "attendance_date": "2026-12-28",
                        "shift_code": "CN3_KHO_CD",
                        "seen_punch_id": "9999",
                    },
                )
                self.assertEqual(r_foreign.status_code, 403)
                # Foreign/cross-day or non-ADD (SUPPRESS) seen_add_adj must be blocked
                for bad_adj in ("foreign-adj-key|1", "sup-key-1|1"):
                    r_bad_adj = client.post(
                        "/api/duyet-cong/edit-modal-save",
                        data={
                            "csrf_token": csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "shift_code": "CN3_KHO_CD",
                            "seen_add_adj": bad_adj,
                        },
                    )
                    self.assertEqual(r_bad_adj.status_code, 403, f"Should reject {bad_adj}")
                mock_write_eng.assert_not_called()
                mock_propose.assert_not_called()

        # Positive case: normalized shift CN3_KHO_CD resolves canonical DB CN3_KHO_CĐ
        with (
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={
                    "employee": {"employeeCode": "PMK00151", "displayName": "Test"},
                    "punches": [
                        {"punchId": 1001, "adjustmentKey": "sup-key-1", "pendingOrAppliedAction": "SUPPRESS"}
                    ],
                    "shifts": [],
                },
            ),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [{"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_CĐ", "scheduleGroup": "KHO_HANG"}],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG"}),
            mock.patch("app.main.get_write_engine", return_value=mock.MagicMock()),
            mock.patch(
                "app.db.record_attendance_decision_and_sync",
                return_value=({"status": "DRAFT", "revision": 1}, False),
            ) as mock_dec,
        ):
            with TestClient(app) as client:
                r_ok = client.post(
                    "/api/duyet-cong/edit-modal-save",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "PMK00151",
                        "attendance_date": "2026-12-28",
                        "shift_code": "CN3_KHO_CD",
                        "seen_punch_id": "1001",
                        "keep_punch_id": "1001",
                    },
                    follow_redirects=False,
                )
                self.assertEqual(r_ok.status_code, 303)
                self.assertEqual(mock_dec.call_args.kwargs["shift_code"], "CN3_KHO_CĐ")

    def test_m3_03_and_04_block_dual_team_employee_day(self) -> None:
        app = create_app()
        kho = PortalUser(email="kho@pmk.vn", role_code="APPROVER_KHO_HANG", auth_source="test", employee_code=None)
        app.dependency_overrides[get_current_user] = lambda: kho
        app.dependency_overrides[require_writes_enabled] = lambda: None
        csrf = make_csrf_token(kho, get_settings())
        with (
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={"employee": {"employeeCode": "PMK00151", "displayName": "Test"}, "punches": [], "shifts": []},
            ),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [
                        {"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_C1", "scheduleGroup": "KHO_HANG"},
                        {"employeeCode": "PMK00151", "shiftCode": "CN3_BH_C2", "scheduleGroup": "BAN_HANG"},
                    ],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG", "BAN_HANG"}),
            mock.patch("app.main.get_write_engine") as mock_write_eng,
        ):
            with TestClient(app) as client:
                self.assertEqual(
                    client.get("/partials/duyet-cong/edit-modal?emp=PMK00151&date=2026-12-28&shift=CN3_KHO_C1").status_code,
                    403,
                )
                self.assertEqual(
                    client.post(
                        "/api/duyet-cong/edit-modal-save",
                        data={
                            "csrf_token": csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "shift_code": "CN3_KHO_C1",
                        },
                    ).status_code,
                    403,
                )
                mock_write_eng.assert_not_called()

    def test_m3_03_and_04_block_draft_second_team_outside_prelim_view(self) -> None:
        app = create_app()
        kho = PortalUser(email="kho@pmk.vn", role_code="APPROVER_KHO_HANG", auth_source="test", employee_code=None)
        app.dependency_overrides[get_current_user] = lambda: kho
        app.dependency_overrides[require_writes_enabled] = lambda: None
        csrf = make_csrf_token(kho, get_settings())
        with (
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={"employee": {"employeeCode": "PMK00151", "displayName": "Test"}, "punches": [], "shifts": []},
            ),
            # Only KHO_HANG appears in vwPrelimReview, but vwScheduleMatrix reveals a DRAFT BAN_HANG shift
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [{"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_C1", "scheduleGroup": "KHO_HANG"}],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG", "BAN_HANG"}),
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.get_write_engine") as mock_write_eng,
        ):
            with TestClient(app) as client:
                self.assertEqual(
                    client.get("/partials/duyet-cong/edit-modal?emp=PMK00151&date=2026-12-28&shift=CN3_KHO_C1").status_code,
                    403,
                )
                self.assertEqual(
                    client.post(
                        "/api/duyet-cong/edit-modal-save",
                        data={
                            "csrf_token": csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "shift_code": "CN3_KHO_C1",
                        },
                    ).status_code,
                    403,
                )
                mock_write_eng.assert_not_called()

    def test_replace_scratch_does_not_clear_version_with_zero_matched_rows(self) -> None:
        calls: list[str] = []

        class _FakeConn:
            def execute(self, stmt, params=None):
                calls.append(str(stmt))
                res = mock.MagicMock()
                res.scalar_one.return_value = 77
                return res

        fake_eng = mock.MagicMock()
        fake_eng.begin.return_value.__enter__.return_value = _FakeConn()
        with (
            mock.patch.object(db, "fetch_existing_schedule_emp_keys", return_value=set()),
            mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7),
        ):
            commit_drive_excel_import_atomic(
                mock.MagicMock(),
                fake_eng,
                drive_file_id="fid-unresolved-only",
                drive_file_name="unresolved.xlsx",
                drive_md5="abc",
                import_style="REPLACE_SCRATCH",
                target_week=52,
                target_year=2026,
                matched=[],
                unresolved=[
                    {
                        "branchCode": "CN1",
                        "shiftCode": "CN1_DP_CD",
                        "attendanceDate": "2026-12-28",
                        "sourceFile": "unresolved.xlsx",
                        "sourceTab": "CN1",
                        "rawName": "UNKNOWN",
                        "lookupKey": "unknown",
                    }
                ],
                actor_email="hr@pmk.vn",
                actor_role="HR",
                normalize_shift_fn=lambda s: s,
            )
        self.assertFalse(any("fnClearScheduleVersionForScratch" in c for c in calls))
        self.assertFalse(any("fnClearPendingUnresolvedForVersion" in c for c in calls))

    def test_punches_detail_and_propose_enforce_team_scope_and_target_punch_day(self) -> None:
        app = create_app()
        kho = PortalUser(email="kho@pmk.vn", role_code="APPROVER_KHO_HANG", auth_source="test", employee_code=None)
        app.dependency_overrides[get_current_user] = lambda: kho
        app.dependency_overrides[require_writes_enabled] = lambda: None
        csrf = make_csrf_token(kho, get_settings())
        with (
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG"}),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [{"employeeCode": "PMK00151", "shiftCode": "UNSCHEDULED", "scheduleGroup": "KHO_HANG"}],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch("app.main.get_write_engine") as mock_write_eng,
        ):
            with TestClient(app) as client:
                self.assertEqual(client.get("/punches/PMK00151/2026-12-28").status_code, 403)
                self.assertEqual(
                    client.post(
                        "/api/punches/propose",
                        data={
                            "csrf_token": csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "action_code": "ADD",
                            "new_time": "08:00",
                        },
                    ).status_code,
                    403,
                )
                mock_write_eng.assert_not_called()

        with (
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"BAN_HANG"}),
            mock.patch("app.main.get_write_engine") as mock_write_eng,
        ):
            with TestClient(app) as client:
                self.assertEqual(client.get("/punches/PMK00151/2026-12-28").status_code, 403)
                self.assertEqual(
                    client.post(
                        "/api/punches/propose",
                        data={
                            "csrf_token": csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "action_code": "ADD",
                            "new_time": "08:00",
                        },
                    ).status_code,
                    403,
                )
                mock_write_eng.assert_not_called()

        with (
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG"}),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [{"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_C1", "scheduleGroup": "KHO_HANG"}],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={"employee": {"employeeCode": "PMK00151"}, "punches": [{"punchId": 1001}], "shifts": []},
            ) as mock_detail,
            mock.patch("app.main.get_write_engine") as mock_write_eng,
        ):
            with TestClient(app) as client:
                self.assertEqual(
                    client.post(
                        "/api/punches/propose",
                        data={
                            "csrf_token": csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "action_code": "SUPPRESS",
                            "target_punch_id": "9999",
                        },
                    ).status_code,
                    403,
                )
                mock_detail.assert_called_once()
                mock_write_eng.assert_not_called()

        hr = PortalUser(email="hr@pmk.vn", role_code="HR", auth_source="test", employee_code=None)
        app.dependency_overrides[get_current_user] = lambda: hr
        hr_csrf = make_csrf_token(hr, get_settings())
        with (
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={"employee": {"employeeCode": "PMK00151"}, "punches": [{"punchId": 1001}], "shifts": []},
            ) as mock_detail_hr,
            mock.patch("app.main.propose_punch_adjustment") as mock_propose_hr,
        ):
            with TestClient(app) as client:
                self.assertEqual(
                    client.post(
                        "/api/punches/propose",
                        data={
                            "csrf_token": hr_csrf,
                            "employee_code": "PMK00151",
                            "attendance_date": "2026-12-28",
                            "action_code": "SUPPRESS",
                            "target_punch_id": "9999",
                        },
                    ).status_code,
                    403,
                )
                mock_detail_hr.assert_called_once()
                mock_propose_hr.assert_not_called()

    def test_migration_086_clear_slot_uses_fnshiftkey_and_runs_as_hr_portal_rw(self) -> None:
        import os

        sql = (Path(__file__).resolve().parent.parent / "db/migrations/086_fix_clear_slot_shiftkey_scd2.sql").read_text(encoding="utf-8")
        self.assertIn("fnShiftKey", sql)
        self.assertNotIn("LIMIT 1", sql)
        pg_url = os.getenv("TEST_PG_URL")
        try:
            conn = psycopg2.connect(pg_url, connect_timeout=2) if pg_url else psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)
        except psycopg2.OperationalError as exc:
            if os.getenv("REQUIRE_LIVE_PG") == "1":
                raise
            self.skipTest(f"Local PG 18 not reachable: {exc}")
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1;')
                branch_id = int(cur.fetchone()[0])
                cur.execute('SELECT "employeeId" FROM hr."coreEmployee" ORDER BY "employeeId" LIMIT 2;')
                emp1, emp2 = [int(r[0]) for r in cur.fetchall()]
                # Seed 1 DRAFT 7-day version + 2 SCD2 template versions sharing fnShiftKey ('CN1_E1_CD')
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2028-01-03', 'DRAFT', 7)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftTemplate" ("shiftCode", "startLocal", "durationMin", "expectedPunches", "validPeriod", "isCurrent", "versionNo", "effectiveStatus")
                    VALUES ('CN1_E1_CĐ', '07:00', 480, 2, tstzrange('2027-01-01', '2027-06-01', '[)'), FALSE, 1, 'SUPERSEDED')
                    RETURNING "templateId";
                    """
                )
                tid_old = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftTemplate" ("shiftCode", "startLocal", "durationMin", "expectedPunches", "validPeriod", "isCurrent", "versionNo", "effectiveStatus")
                    VALUES ('CN1_E1_CD', '07:00', 480, 2, tstzrange('2027-06-01', NULL, '[)'), TRUE, 2, 'ACTIVE')
                    RETURNING "templateId";
                    """
                )
                tid_new = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "scheduleGroup", "rowHash")
                    VALUES (%s, 'CN1_E1_CD', 'KHO_HANG', REPEAT('0', 64))
                    ON CONFLICT DO NOTHING;
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftAssignment" ("versionId", "employeeId", "templateId", "attendanceDate", "period", "restBlock")
                    VALUES
                      (%s, %s, %s, '2028-01-04', tstzrange('2028-01-04 07:00+07', '2028-01-04 15:00+07', '[)'), tstzrange('2028-01-04 15:00+07', '2028-01-04 23:00+07', '[)')),
                      (%s, %s, %s, '2028-01-04', tstzrange('2028-01-04 07:00+07', '2028-01-04 15:00+07', '[)'), tstzrange('2028-01-04 15:00+07', '2028-01-04 23:00+07', '[)'));
                    """,
                    (vid, emp1, tid_old, vid, emp2, tid_new),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus")
                    VALUES (%s, 'KHO_HANG', 'PENDING_APPROVAL');
                    """,
                    (vid,),
                )

                # 1. OPS_PAYROLL must get 42501 on PENDING_APPROVAL group
                cur.execute("SAVEPOINT sp_ops;")
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(
                        """SELECT hr."fnClearScheduleSlotForReplace"(%s, 'CN1_E1_CD', '2028-01-04', 'ops@test.local', 'OPS_PAYROLL');""",
                        (vid,),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_ops;")

                # 2. HR clears BOTH SCD2 template rows (CĐ + CD) matching fnShiftKey
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                cur.execute(
                    """SELECT hr."fnClearScheduleSlotForReplace"(%s, 'CN1_E1_CD', '2028-01-04', 'hr@test.local', 'HR');""",
                    (vid,),
                )
                self.assertEqual(cur.fetchone()[0], 2)
                cur.execute("RESET ROLE;")

                # 3. Multi-week (horizonDays=14) must raise 22023 on fnClearScheduleVersionForScratch
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2028-02-07', 'DRAFT', 14)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid_multi = int(cur.fetchone()[0])
                cur.execute("SAVEPOINT sp_mw;")
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                with self.assertRaises(psycopg2.errors.InvalidParameterValue):
                    cur.execute(
                        """SELECT hr."fnClearScheduleVersionForScratch"(%s, 'hr@test.local', 'HR');""",
                        (vid_multi,),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_mw;")

                # 4. OPS_PAYROLL on PUBLISHED version must raise 42501 (not silently return 0)
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2028-03-06', 'PUBLISHED', 7)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid_pub = int(cur.fetchone()[0])
                cur.execute("SAVEPOINT sp_pub;")
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                    cur.execute(
                        """SELECT hr."fnClearScheduleVersionForScratch"(%s, 'ops@test.local', 'OPS_PAYROLL');""",
                        (vid_pub,),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_pub;")
            conn.rollback()
        finally:
            conn.close()

    def test_m3_03_and_04_edit_modal_and_save_block_cross_team_approver(self) -> None:
        app = create_app()
        approver = PortalUser(
            email="banhang@pmk.vn",
            role_code="APPROVER_BAN_HANG",
            auth_source="test",
            employee_code=None,
        )
        app.dependency_overrides[get_current_user] = lambda: approver
        app.dependency_overrides[require_writes_enabled] = lambda: None
        settings = get_settings()
        csrf = make_csrf_token(approver, settings)

        with (
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={"employee": {"employeeCode": "PMK00151", "displayName": "Test"}, "punches": [], "shifts": []},
            ),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={"rows": [], "counts": {}, "filter_options": {}},
            ),
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG"}),
            mock.patch("app.main.get_write_engine") as mock_write_eng,
            mock.patch("app.main.propose_punch_adjustment") as mock_propose,
        ):
            with TestClient(app) as client:
                r_get = client.get(
                    "/partials/duyet-cong/edit-modal?emp=PMK00151&date=2026-12-28&shift=CN3_TX_Ca1"
                )
                self.assertEqual(r_get.status_code, 403)

                r_post = client.post(
                    "/api/duyet-cong/edit-modal-save",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "PMK00151",
                        "attendance_date": "2026-12-28",
                        "shift_code": "CN3_TX_Ca1",
                        "add_punch_time": "15:10",
                    },
                )
                self.assertEqual(r_post.status_code, 403)
                mock_write_eng.assert_not_called()
                mock_propose.assert_not_called()

    def test_m3_05_migration_085_allows_replace_scratch(self) -> None:
        sql = (Path(__file__).resolve().parent.parent / "db/migrations/085_allow_replace_scratch_in_batch_rpc.sql").read_text(encoding="utf-8")
        self.assertIn("'REPLACE_SCRATCH'", sql)
        import os

        pg_url = os.getenv("TEST_PG_URL")
        try:
            if pg_url:
                conn = psycopg2.connect(pg_url, connect_timeout=2)
            else:
                conn = psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)
        except psycopg2.OperationalError as exc:
            if os.getenv("REQUIRE_LIVE_PG") == "1":
                raise
            self.skipTest(f"Local PG 18 not reachable: {exc}")
        try:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                cur.execute(
                    """SELECT hr."fnRecordExcelImportBatch"('test-e1', 'test.xlsx', '', 'REPLACE_SCRATCH', 52, 2026, 0, 0, 0, 0, 'hr@test.local', 'HR');"""
                )
                bid = cur.fetchone()[0]
                self.assertGreater(int(bid), 0)
            conn.rollback()
        finally:
            conn.close()

    def test_m3_11_sync_daemon_uses_failed_not_error(self) -> None:
        src = (Path(__file__).resolve().parent.parent / "ingest/mitaco/syncDaemon.py").read_text(encoding="utf-8")
        self.assertNotIn('status_code="ERROR"', src)
        self.assertIn('status_code="FAILED"', src)

    def test_m3_13_fetch_prelim_review_ignores_pass_reason_filter(self) -> None:
        captured: list[str] = []
        fake_conn = mock.MagicMock()

        def _fake_exec(stmt, params=None):
            captured.append(str(stmt))
            m = mock.MagicMock()
            m.mappings.return_value.all.return_value = []
            return m

        fake_conn.execute.side_effect = _fake_exec
        fake_eng = mock.MagicMock()
        fake_eng.connect.return_value.__enter__.return_value = fake_conn

        fetch_prelim_review(
            fake_eng,
            tab="attention",
            date_from=datetime.date(2026, 12, 1),
            date_to=datetime.date(2026, 12, 31),
            col_filters={"passReason": ["__EMPTY__"]},
            include_filter_options=False,
        )
        self.assertEqual(len(captured), 1)
        self.assertNotIn("passReason", captured[0])

    def test_replace_scratch_rolls_back_when_all_matched_rows_collide_with_locked(self) -> None:
        calls: list[str] = []
        surviving_calls = 0

        class _FakeConn:
            def execute(self, stmt, params=None):
                nonlocal surviving_calls
                s = str(stmt)
                calls.append(s)
                res = mock.MagicMock()
                if "fnClearScheduleVersionForScratch" in s:
                    res.scalar_one.return_value = 3
                elif "vwScheduleMatrix" in s and 'WHERE "versionId" = :vid' in s:
                    surviving_calls += 1
                    res.all.return_value = [(7, "CN1_DP_CD", "2026-12-28", "NV01")]
                elif "vwScheduleMatrix" in s:
                    res.all.return_value = [(7, "CN1_DP_CD", datetime.date(2026, 12, 28), "NV01")]
                elif "fnRecordExcelImportBatch" in s:
                    res.scalar_one.return_value = 88
                else:
                    res.all.return_value = []
                return res

        fake_eng = mock.MagicMock()
        fake_eng.begin.return_value.__enter__.return_value = _FakeConn()
        with mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7):
            with self.assertRaisesRegex(ValueError, "trùng với ca đã khóa"):
                commit_drive_excel_import_atomic(
                    mock.MagicMock(),
                    fake_eng,
                    drive_file_id="fid-locked-only",
                    drive_file_name="locked.xlsx",
                    drive_md5="def",
                    import_style="REPLACE_SCRATCH",
                    target_week=52,
                    target_year=2026,
                    matched=[
                        {
                            "branchCode": "CN1",
                            "shiftCode": "CN1_DP_CD",
                            "attendanceDate": "2026-12-28",
                            "employeeCode": "NV01",
                            "sourceFile": "locked.xlsx",
                            "sourceTab": "CN1",
                            "rawName": "A",
                        }
                    ],
                    unresolved=[],
                    actor_email="hr@pmk.vn",
                    actor_role="HR",
                    normalize_shift_fn=lambda s: s,
                )
        self.assertEqual(surviving_calls, 1)
        self.assertTrue(any("fnLockScheduleVersionForImport" in c for c in calls))
        self.assertFalse(any("fnAddScheduleCell" in c for c in calls))

    def test_replace_scratch_preserves_pending_unresolved_when_zero_deleted_and_all_locked(self) -> None:
        calls: list[str] = []

        class _FakeConn:
            def execute(self, stmt, params=None):
                s = str(stmt)
                calls.append(s)
                res = mock.MagicMock()
                if "fnClearScheduleVersionForScratch" in s:
                    res.scalar_one.return_value = 0
                elif "vwScheduleMatrix" in s and 'WHERE "versionId" = :vid' in s:
                    res.all.return_value = [(7, "CN1_DP_CD", "2026-12-28", "NV01")]
                elif "vwScheduleMatrix" in s:
                    res.all.return_value = [(7, "CN1_DP_CD", datetime.date(2026, 12, 28), "NV01")]
                elif "fnRecordExcelImportBatch" in s:
                    res.scalar_one.return_value = 89
                else:
                    res.all.return_value = []
                return res

        fake_eng = mock.MagicMock()
        fake_eng.begin.return_value.__enter__.return_value = _FakeConn()
        with mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7):
            commit_drive_excel_import_atomic(
                mock.MagicMock(),
                fake_eng,
                drive_file_id="fid-locked-idempotent",
                drive_file_name="locked.xlsx",
                drive_md5="ghi",
                import_style="REPLACE_SCRATCH",
                target_week=52,
                target_year=2026,
                matched=[
                    {
                        "branchCode": "CN1",
                        "shiftCode": "CN1_DP_CD",
                        "attendanceDate": "2026-12-28",
                        "employeeCode": "NV01",
                        "sourceFile": "locked.xlsx",
                        "sourceTab": "CN1",
                        "rawName": "A",
                    }
                ],
                unresolved=[],
                actor_email="hr@pmk.vn",
                actor_role="HR",
                normalize_shift_fn=lambda s: s,
            )
        self.assertFalse(any("fnClearPendingUnresolvedForVersion" in c for c in calls))
        self.assertFalse(any("fnAddScheduleCell" in c for c in calls))

    def test_edit_modal_dedupes_cd_shift_variants_in_expected_punches(self) -> None:
        app = create_app()
        kho = PortalUser(email="kho@pmk.vn", role_code="APPROVER_KHO_HANG", auth_source="test", employee_code=None)
        app.dependency_overrides[get_current_user] = lambda: kho
        with (
            mock.patch(
                "app.main.fetch_punch_day_detail",
                return_value={"employee": {"employeeCode": "PMK00151", "displayName": "Test"}, "punches": [], "shifts": []},
            ),
            mock.patch(
                "app.main.fetch_prelim_review",
                return_value={
                    "rows": [
                        {"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_CĐ", "scheduleGroup": "KHO_HANG", "startLocal": "08:00", "endLocal": "18:00"},
                        {"employeeCode": "PMK00151", "shiftCode": "CN3_KHO_CD", "scheduleGroup": "KHO_HANG", "startLocal": "08:00", "endLocal": "18:00"},
                    ],
                    "counts": {},
                    "filter_options": {},
                },
            ),
            mock.patch("app.main.fetch_employee_day_schedule_groups", return_value={"KHO_HANG"}),
            mock.patch("app.main.fetch_shift_expected_punches", return_value=2) as mock_exp,
            mock.patch("app.main.get_engine", return_value=mock.MagicMock()),
        ):
            with TestClient(app) as client:
                r = client.get("/partials/duyet-cong/edit-modal?emp=PMK00151&date=2026-12-28&shift=CN3_KHO_CD")
                self.assertEqual(r.status_code, 200)
                self.assertEqual(mock_exp.call_count, 1)

    def test_migration_086_sparse_cross_week_and_import_lock_rpc(self) -> None:
        import os

        pg_url = os.getenv("TEST_PG_URL")
        try:
            if pg_url:
                conn = psycopg2.connect(pg_url, connect_timeout=2)
            else:
                conn = psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)
        except psycopg2.OperationalError as exc:
            if os.getenv("REQUIRE_LIVE_PG") == "1":
                raise
            self.skipTest(f"Local PG 18 not reachable: {exc}")
        try:
            with conn.cursor() as cur:
                # Verify fnToggleScheduleDayLock includes the shared day-lock advisory lock.
                cur.execute(
                    """
                    SELECT pg_get_functiondef(p.oid)
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'hr' AND p.proname = 'fnToggleScheduleDayLock';
                    """
                )
                self.assertIn("hr_sched_day_lock|", cur.fetchone()[0])

                # Seed a sparse cross-week version: horizonDays=7, periodStart=2027-06-07,
                # rows on 2027-06-13 (Sun) and 2027-06-14 (Mon) -> MAX-MIN=1, yet out of week!
                cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1')
                bid = int(cur.fetchone()[0])
                cur.execute('SELECT "employeeId" FROM hr."coreEmployee" ORDER BY "employeeId" LIMIT 1')
                eid = int(cur.fetchone()[0])
                cur.execute('SELECT "templateId" FROM hr."coreShiftTemplate" ORDER BY "templateId" LIMIT 1')
                tid = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "horizonDays", "status")
                    VALUES (%s, '2027-06-07', 7, 'DRAFT')
                    RETURNING "versionId"
                    """,
                    (bid,),
                )
                vid = int(cur.fetchone()[0])
                for d_str in ("2027-06-13", "2027-06-14"):
                    cur.execute(
                        """
                        INSERT INTO hr."coreShiftAssignment" (
                            "versionId", "employeeId", "templateId", "attendanceDate", "period", "origin"
                        ) VALUES (
                            %s, %s, %s, %s::date,
                            tstzrange((%s::date + time '08:00') AT TIME ZONE 'Asia/Ho_Chi_Minh',
                                      (%s::date + time '12:00') AT TIME ZONE 'Asia/Ho_Chi_Minh', '[)'),
                            'OVERRIDE'
                        )
                        """,
                        (vid, eid, tid, d_str, d_str, d_str),
                    )
                cur.execute('SELECT "branchCode" FROM hr."coreBranch" WHERE "branchId" = %s', (bid,))
                bcode = str(cur.fetchone()[0])
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                cur.execute('SELECT hr."fnLockScheduleVersionForImport"(%s, \'HR\')', (vid,))
                cur.execute(
                    'SELECT * FROM hr."fnToggleScheduleDayLock"(%s, %s::date, TRUE, \'hr@test.local\', \'HR\')',
                    (bcode, "2026-12-28"),
                )
                lock_row = cur.fetchone()
                self.assertTrue(bool(lock_row[2]))
                with self.assertRaises(psycopg2.Error) as ctx:
                    cur.execute('SELECT hr."fnClearScheduleVersionForScratch"(%s, \'hr@test.local\', \'HR\')', (vid,))
                self.assertEqual(ctx.exception.pgcode, "22023")
            conn.rollback()
        finally:
            conn.close()

    def test_migration_087_propose_scope_and_add_cell_approval_guard(self) -> None:
        import os

        sql_path = Path(__file__).resolve().parent.parent / "db/migrations/087_harden_propose_scope_and_add_cell_lock.sql"
        self.assertTrue(sql_path.exists())
        db_src = (Path(__file__).resolve().parent.parent / "app/db.py").read_text(encoding="utf-8")
        self.assertIn('hr."vwShiftEffectiveHistory"', db_src)
        self.assertIn('hr."fnShiftKey"("shiftCode"::text) = hr."fnShiftKey"(:sc)', db_src)
        self.assertIn("AND \"effectiveStatus\" = 'ACTIVE'", db_src)

        pg_url = os.getenv("TEST_PG_URL")
        try:
            conn = psycopg2.connect(pg_url, connect_timeout=2) if pg_url else psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", connect_timeout=2)
        except psycopg2.OperationalError as exc:
            if os.getenv("REQUIRE_LIVE_PG") == "1":
                raise
            self.skipTest(f"Local PG 18 not reachable: {exc}")
        try:
            with conn.cursor() as cur:
                cur.execute('SELECT "branchId" FROM hr."coreBranch" ORDER BY "branchId" LIMIT 1;')
                branch_id = int(cur.fetchone()[0])
                cur.execute('SELECT "employeeCode", "deviceEmployeeCode" FROM hr."coreEmployee" WHERE "isCurrent" = TRUE ORDER BY "employeeId" LIMIT 1;')
                emp_code, dev_code = [str(x) for x in cur.fetchone()]
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2028-02-07', 'DRAFT', 7)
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
                        'CN1_E1B_CD', '07:00', 480, 2,
                        tstzrange('2026-01-01', NULL, '[)'), TRUE, 1, 'ACTIVE', daterange('2026-01-01', NULL, '[)')
                    );
                    """
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreBranchShift" ("branchId", "shiftCode", "scheduleGroup", "rowHash")
                    VALUES (%s, 'CN1_E1B_CD', 'KHO_HANG', REPEAT('0', 64))
                    ON CONFLICT DO NOTHING;
                    """,
                    (branch_id,),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus")
                    VALUES (%s, 'KHO_HANG', 'APPROVED');
                    """,
                    (vid,),
                )
                # Insert a punch on 2026-12-27 to verify cross-day SUPPRESS on 2026-12-28 fails closed.
                cur.execute(
                    """
                    INSERT INTO hr."corePunch" (
                        "deviceEmployeeCode", "punchDate", "punchSource", "punchHash"
                    ) VALUES (
                        %s, '2026-12-27 08:00:00+07'::timestamptz, 'MITA', REPEAT('a', 64)
                    )
                    RETURNING "punchId";
                    """,
                    (dev_code,),
                )
                other_day_punch_id = int(cur.fetchone()[0])
                cur.execute("SET LOCAL ROLE hr_portal_rw;")
                with self.assertRaises(psycopg2.Error) as ctx1:
                    cur.execute("SAVEPOINT sp1;")
                    cur.execute(
                        'SELECT * FROM hr."fnAddScheduleCell"(%s, \'CN1_E1B_CĐ\', \'2028-02-07\'::date, %s, \'\', \'ops@test.local\', \'OPS_PAYROLL\')',
                        (vid, emp_code),
                    )
                self.assertEqual(ctx1.exception.pgcode, "42501")
                self.assertIn("Nhóm lịch đã duyệt", str(ctx1.exception))
                cur.execute("ROLLBACK TO SAVEPOINT sp1;")

                # Verify vwShiftEffectiveHistory lookup matches CĐ against CD template directly in PG18
                # AND respects effectivePeriod date bounds (in-range=2, out-of-range=None).
                cur.execute(
                    """
                    SELECT "expectedPunches"
                    FROM hr."vwShiftEffectiveHistory"
                    WHERE hr."fnShiftKey"("shiftCode"::text) = hr."fnShiftKey"('CN1_E1B_CĐ')
                      AND "effectiveStatus" = 'ACTIVE'
                      AND "effectivePeriod" IS NOT NULL
                      AND "effectivePeriod" @> '2028-02-07'::date
                    ORDER BY "versionNo" DESC, "templateId" DESC
                    LIMIT 1;
                    """
                )
                self.assertEqual(cur.fetchone()[0], 2)
                cur.execute(
                    """
                    SELECT "expectedPunches"
                    FROM hr."vwShiftEffectiveHistory"
                    WHERE hr."fnShiftKey"("shiftCode"::text) = hr."fnShiftKey"('CN1_E1B_CĐ')
                      AND "effectiveStatus" = 'ACTIVE'
                      AND "effectivePeriod" IS NOT NULL
                      AND "effectivePeriod" @> '2025-01-01'::date
                    ORDER BY "versionNo" DESC, "templateId" DESC
                    LIMIT 1;
                    """
                )
                self.assertIsNone(cur.fetchone())

                # Positive path: HR CAN add CN1_E1B_CĐ to the same APPROVED DRAFT version.
                cur.execute(
                    'SELECT * FROM hr."fnAddScheduleCell"(%s, \'CN1_E1B_CĐ\', \'2028-02-07\'::date, %s, \'\', \'hr@test.local\', \'HR\')',
                    (vid, emp_code),
                )
                self.assertIsNotNone(cur.fetchone()[0])

                # Positive path for APPROVER_KHO_HANG: seed a PAST, LOCKED, APPROVED KHO_HANG day
                # (vwPrelimReview only includes dates < today VN with coreScheduleDayLock.isLocked = TRUE).
                cur.execute("RESET ROLE;")
                cur.execute(
                    """
                    INSERT INTO hr."corePayrollPeriod" ("periodMonth", "periodStatus")
                    VALUES ('2026-12-01', 'OPEN')
                    ON CONFLICT ("periodMonth") DO UPDATE SET "periodStatus" = 'OPEN';
                    """
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedVersion" ("branchId", "periodStart", "status", "horizonDays")
                    VALUES (%s, '2026-12-21', 'PUBLISHED', 7)
                    RETURNING "versionId";
                    """,
                    (branch_id,),
                )
                vid_past = int(cur.fetchone()[0])
                cur.execute(
                    """
                    INSERT INTO hr."coreSchedGroupApproval" ("versionId", "scheduleGroup", "approvalStatus")
                    VALUES (%s, 'KHO_HANG', 'APPROVED');
                    """,
                    (vid_past,),
                )
                cur.execute(
                    """
                    SELECT "templateId", "employeeId"
                    FROM (SELECT "templateId" FROM hr."coreShiftTemplate" WHERE "shiftCode" = 'CN1_E1B_CD' LIMIT 1) t
                    CROSS JOIN (SELECT "employeeId" FROM hr."coreEmployee" WHERE "employeeCode" = %s AND "isCurrent" = TRUE LIMIT 1) e;
                    """,
                    (emp_code,),
                )
                tid_past, eid_past = [int(x) for x in cur.fetchone()]
                cur.execute(
                    """
                    INSERT INTO hr."coreShiftAssignment" (
                        "versionId", "employeeId", "templateId", "attendanceDate", "period", "origin"
                    ) VALUES (
                        %s, %s, %s, '2026-12-21'::date,
                        tstzrange('2026-12-21 07:00:00+07'::timestamptz, '2026-12-21 15:00:00+07'::timestamptz, '[)'),
                        'OVERRIDE'
                    );
                    """,
                    (vid_past, eid_past, tid_past),
                )
                cur.execute(
                    """
                    INSERT INTO hr."coreScheduleDayLock" ("branchId", "attendanceDate", "isLocked", "lockedBy", "lockedDate")
                    VALUES (%s, '2026-12-21'::date, TRUE, 'hr@test.local', clock_timestamp())
                    ON CONFLICT ("branchId", "attendanceDate") DO UPDATE SET "isLocked" = TRUE;
                    """,
                    (branch_id,),
                )
                cur.execute("SET LOCAL ROLE hr_portal_rw;")

                # In-team APPROVER_KHO_HANG proposal on past LOCKED KHO_HANG day MUST succeed (exercises vwPrelimReview query!).
                cur.execute(
                    """
                    SELECT * FROM hr."fnProposePunchAdjustment"(
                        %s, '2026-12-21'::date, 'ADD', NULL,
                        '2026-12-21 07:05:00+07'::timestamptz,
                        'MISSING_PUNCH', 'EVID-1', 'ok note',
                        'kho@test.local', 'APPROVER_KHO_HANG', 'idem-e1b-happy'
                    )
                    """,
                    (emp_code,),
                )
                adj_row = cur.fetchone()
                self.assertEqual(adj_row[3], "PROPOSED")
                happy_id = int(adj_row[0])

                # Exact idempotency replay returns the SAME adjustmentId.
                cur.execute(
                    """
                    SELECT * FROM hr."fnProposePunchAdjustment"(
                        %s, '2026-12-21'::date, 'ADD', NULL,
                        '2026-12-21 07:05:00+07'::timestamptz,
                        'MISSING_PUNCH', 'EVID-1', 'ok note',
                        'kho@test.local', 'APPROVER_KHO_HANG', 'idem-e1b-happy'
                    )
                    """,
                    (emp_code,),
                )
                self.assertEqual(int(cur.fetchone()[0]), happy_id)

                # Mismatched idempotency replay (different evidenceRef) MUST fail closed with 22023.
                with self.assertRaises(psycopg2.Error) as ctx_idem:
                    cur.execute("SAVEPOINT sp_idem;")
                    cur.execute(
                        """
                        SELECT * FROM hr."fnProposePunchAdjustment"(
                            %s, '2026-12-21'::date, 'ADD', NULL,
                            '2026-12-21 07:05:00+07'::timestamptz,
                            'MISSING_PUNCH', 'EVID-DIFFERENT', 'ok note',
                            'kho@test.local', 'APPROVER_KHO_HANG', 'idem-e1b-happy'
                        )
                        """,
                        (emp_code,),
                    )
                self.assertEqual(ctx_idem.exception.pgcode, "22023")
                cur.execute("ROLLBACK TO SAVEPOINT sp_idem;")

                # Direct DB call as APPROVER_BAN_HANG on an unscheduled day must fail closed (42501).
                with self.assertRaises(psycopg2.Error) as ctx2:
                    cur.execute("SAVEPOINT sp2;")
                    cur.execute(
                        """
                        SELECT * FROM hr."fnProposePunchAdjustment"(
                            %s, '2026-12-28'::date, 'ADD', NULL,
                            '2026-12-28 08:00:00+07'::timestamptz,
                            'MISSING_PUNCH', NULL, 'test',
                            'bh@test.local', 'APPROVER_BAN_HANG', 'idem-e1b-test'
                        )
                        """,
                        (emp_code,),
                    )
                self.assertEqual(ctx2.exception.pgcode, "42501")
                self.assertIn("thuộc đội BAN_HANG", str(ctx2.exception))
                cur.execute("ROLLBACK TO SAVEPOINT sp2;")

                # Direct DB call as HR trying to SUPPRESS a 2026-12-27 punch under 2026-12-28 must fail closed (42501).
                with self.assertRaises(psycopg2.Error) as ctx3:
                    cur.execute("SAVEPOINT sp3;")
                    cur.execute(
                        """
                        SELECT * FROM hr."fnProposePunchAdjustment"(
                            %s, '2026-12-28'::date, 'SUPPRESS', %s,
                            NULL, 'DUPLICATE', NULL, 'cross-day test',
                            'hr@test.local', 'HR', 'idem-e1b-cross-day'
                        )
                        """,
                        (emp_code, other_day_punch_id),
                    )
                self.assertEqual(ctx3.exception.pgcode, "42501")
                self.assertIn("does not belong to attendance date", str(ctx3.exception))
                cur.execute("ROLLBACK TO SAVEPOINT sp3;")
            conn.rollback()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()

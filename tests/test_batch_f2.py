"""Regression tests for Batch F2 (M3-22 atomic cell+flags tx, M3-23 rev=0, M3-26 bulk approve guards)."""

from __future__ import annotations

import datetime
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.auth import make_csrf_token
from app.config import Settings, get_settings
from app.db import add_schedule_cell, update_schedule_cell
from app.main import app, get_engine, get_write_engine


class BatchF2Tests(unittest.TestCase):
    def test_m3_22_add_and_update_cell_execute_flags_in_same_transaction(self) -> None:
        mock_eng = MagicMock()
        mock_conn = mock_eng.begin.return_value.__enter__.return_value
        mock_res_add = MagicMock()
        mock_res_add.mappings.return_value.one.return_value = {"assignmentId": 42, "actionCode": "ADD"}
        mock_conn.execute.side_effect = [mock_res_add, MagicMock()]
        add_schedule_cell(
            mock_eng,
            version_id=1,
            shift_code="CN1_DP_CD",
            attendance_date=datetime.date(2028, 3, 6),
            employee_code="EMP001",
            cell_suffix="",
            actor_email="hr@pmk.local",
            actor_role="HR",
            flags={"allow_early": True, "allow_late": False, "extra_shift_flag": False, "note": "ok"},
        )
        # Exactly one transaction entered and two statements executed (add + flags).
        self.assertEqual(mock_eng.begin.call_count, 1)
        self.assertEqual(mock_conn.execute.call_count, 2)
        self.assertIn("fnUpdateScheduleCellFlags", str(mock_conn.execute.call_args_list[1].args[0]))

        mock_eng2 = MagicMock()
        mock_conn2 = mock_eng2.begin.return_value.__enter__.return_value
        mock_res_upd = MagicMock()
        mock_res_upd.mappings.return_value.one.return_value = {"assignmentId": 42, "actionCode": "REASSIGN"}
        mock_conn2.execute.side_effect = [mock_res_upd, RuntimeError("flag boom")]
        with self.assertRaisesRegex(RuntimeError, "flag boom"):
            update_schedule_cell(
                mock_eng2,
                assignment_id=42,
                expected_employee_id=1,
                expected_cell_suffix="",
                new_employee_code="EMP002",
                new_cell_suffix="",
                actor_email="hr@pmk.local",
                actor_role="HR",
                flags={"allow_early": False, "allow_late": True, "extra_shift_flag": False, "note": ""},
            )
        self.assertEqual(mock_eng2.begin.call_count, 1)

    def test_m3_26_bulk_approve_rejects_bad_dates_and_preserves_query_filter(self) -> None:
        settings = Settings(dev_user_email="hr@pmk.local", dev_user_role="HR", allow_local_dev_writes=True)
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        app.dependency_overrides[get_write_engine] = lambda: MagicMock()
        try:
            client = TestClient(app)
            # Get a valid masked CSRF token matching the dev HR user.
            from app.auth import PortalUser

            user = PortalUser(email=settings.dev_user_email, role_code="HR", auth_source="dev")
            csrf = make_csrf_token(user, settings)

            # Bad date on approve_all_pending must return 400 (never silently wipe both bounds).
            with patch("app.main.fetch_pending_decision_ids") as mock_pend:
                r1 = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={"csrf_token": csrf, "approve_all_pending": "1", "date_from": "bad-date", "date_to": "2026-12-31"},
                )
            self.assertEqual(r1.status_code, 400)
            mock_pend.assert_not_called()

            # Bad date on approve_all_good must return 400.
            with patch("app.main.fetch_prelim_review") as mock_good:
                r2 = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={"csrf_token": csrf, "approve_all_good": "1", "date_from": "2026-99-99"},
                )
            self.assertEqual(r2.status_code, 400)
            mock_good.assert_not_called()

            # Valid approve_all_good must forward active q filter to fetch_prelim_review.
            with (
                patch("app.main.fetch_prelim_review", return_value={"rows": []}) as mock_good2,
                patch("app.main.bulk_approve_attendance_decisions", return_value={"approvedCount": 0, "skippedCount": 0}),
            ):
                r3 = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={"csrf_token": csrf, "approve_all_good": "1", "q": "EMP001", "date_from": "2026-12-01", "date_to": "2026-12-31"},
                    follow_redirects=False,
                )
            self.assertEqual(r3.status_code, 303)
            self.assertEqual(mock_good2.call_args.kwargs["query"], "EMP001")
        finally:
            app.dependency_overrides.clear()

    def test_m3_23_record_decision_preserves_revision_zero_and_rejects_negative(self) -> None:
        from app.auth import PortalUser

        settings = Settings(dev_user_email="hr@pmk.local", dev_user_role="HR", allow_local_dev_writes=True)
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        app.dependency_overrides[get_write_engine] = lambda: MagicMock()
        try:
            client = TestClient(app)
            user = PortalUser(email=settings.dev_user_email, role_code="HR", auth_source="dev")
            csrf = make_csrf_token(user, settings)
            with patch(
                "app.db.record_attendance_decision_and_sync",
                return_value=({"decisionId": 1, "revision": 1}, False),
            ) as mock_rec:
                r0 = client.post(
                    "/api/duyet-cong/record",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "EMP001",
                        "attendance_date": "2026-12-22",
                        "shift_code": "CN1_DP_CD",
                        "expected_rev": "0",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(r0.status_code, 303)
            self.assertEqual(mock_rec.call_args.kwargs["expected_rev"], 0)

            with patch("app.db.record_attendance_decision_and_sync") as mock_neg:
                rneg = client.post(
                    "/api/duyet-cong/record",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "EMP001",
                        "attendance_date": "2026-12-22",
                        "shift_code": "CN1_DP_CD",
                        "expected_rev": "-1",
                    },
                )
            self.assertEqual(rneg.status_code, 422)
            mock_neg.assert_not_called()
        finally:
            app.dependency_overrides.clear()

    def test_m3_36_prelim_kpi_counts_exclude_needs_attention(self) -> None:
        from app.db import fetch_prelim_review

        mock_engine = MagicMock()
        mock_conn = mock_engine.connect.return_value.__enter__.return_value
        mock_conn.execute.return_value.mappings.return_value.all.return_value = []
        fetch_prelim_review(
            mock_engine,
            date_from=datetime.date(2026, 12, 1),
            date_to=datetime.date(2026, 12, 31),
        )
        executed_sql = str(mock_conn.execute.call_args.args[0])
        for key in ("'brd_good'", "'kho_good'", "'ban_good'"):
            idx = executed_sql.index(key)
            self.assertIn('NOT "needsAttention"', executed_sql[idx : idx + 120])

    def test_edit_modal_add_shift_endpoint_rbac_and_happy_path(self) -> None:
        from app.auth import PortalUser

        hr_settings = Settings(dev_user_email="hr@pmk.local", dev_user_role="HR", allow_local_dev_writes=True)
        kho_settings = Settings(dev_user_email="kho@pmk.local", dev_user_role="APPROVER_KHO_HANG", allow_local_dev_writes=True)
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        app.dependency_overrides[get_write_engine] = lambda: MagicMock()
        try:
            client = TestClient(app)
            # Team approver MUST receive 403 and never invoke add_schedule_shift_synced.
            app.dependency_overrides[get_settings] = lambda: kho_settings
            kho_csrf = make_csrf_token(PortalUser(email=kho_settings.dev_user_email, role_code="APPROVER_KHO_HANG", auth_source="dev"), kho_settings)
            with patch("app.db.add_schedule_shift_synced") as mock_sync_denied:
                r403 = client.post(
                    "/api/duyet-cong/edit-modal-add-shift",
                    data={
                        "csrf_token": kho_csrf,
                        "employee_code": "EMP001",
                        "branch_code": "CN1",
                        "new_shift_code": "CN1_DP_CD",
                        "attendance_date": "2028-03-06",
                    },
                )
            self.assertEqual(r403.status_code, 403)
            mock_sync_denied.assert_not_called()

            # HR clicking + Thêm ca without picking new_shift_code MUST return 422
            # even when the hidden current shift_code is populated.
            app.dependency_overrides[get_settings] = lambda: hr_settings
            hr_csrf = make_csrf_token(PortalUser(email=hr_settings.dev_user_email, role_code="HR", auth_source="dev"), hr_settings)
            with patch("app.db.add_schedule_shift_synced") as mock_sync_empty:
                r422 = client.post(
                    "/api/duyet-cong/edit-modal-add-shift",
                    data={
                        "csrf_token": hr_csrf,
                        "employee_code": "EMP001",
                        "branch_code": "CN1",
                        "shift_code": "CN1_DP_CD",
                        "new_shift_code": "",
                        "attendance_date": "2028-03-06",
                    },
                )
            self.assertEqual(r422.status_code, 422)
            mock_sync_empty.assert_not_called()

            # HR happy path runs atomic add_schedule_shift_synced and redirects with msg.
            with patch(
                "app.db.add_schedule_shift_synced",
                return_value={"assignmentId": 99, "versionId": 77, "relocked": True},
            ) as mock_sync:
                r303 = client.post(
                    "/api/duyet-cong/edit-modal-add-shift",
                    data={
                        "csrf_token": hr_csrf,
                        "employee_code": "EMP001",
                        "branch_code": "CN1",
                        "new_shift_code": "CN1_DP_CD",
                        "attendance_date": "2028-03-06",
                        "return_to": "/duyet-cong/so-bo?tab=attention#row-1",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(r303.status_code, 303)
            mock_sync.assert_called_once()
            self.assertEqual(mock_sync.call_args.kwargs["shift_code"], "CN1_DP_CD")
            self.assertIn("msg=", r303.headers["location"])
            self.assertTrue(r303.headers["location"].startswith("/duyet-cong/so-bo?tab=attention&msg="))
        finally:
            app.dependency_overrides.clear()

    def test_add_schedule_shift_synced_refuses_locked_day_for_all_roles(self) -> None:
        from app.db import add_schedule_shift_synced, sync_schedule_cell_flags_from_review

        # Unlocked day succeeds cleanly in ONE write_engine.begin() tx without touching read_engine.
        read_eng = MagicMock()
        write_eng = MagicMock()
        wconn = write_eng.begin.return_value.__enter__.return_value
        r_period = MagicMock()
        r_period.scalar_one_or_none.return_value = "OPEN"
        r_vid = MagicMock()
        r_vid.scalar_one.return_value = 5
        r_locked = MagicMock()
        r_locked.scalar_one.return_value = False
        r_add = MagicMock()
        r_add.mappings.return_value.one.return_value = {"assignmentId": 123}
        wconn.execute.side_effect = [r_period, r_vid, r_locked, r_add]
        res = add_schedule_shift_synced(
            write_eng,
            read_eng,
            branch_code="CN1",
            attendance_date=datetime.date(2026, 12, 28),
            shift_code="CN1_DP_CD",
            employee_code="PMK00036",
            actor_email="hr@pmk.local",
            actor_role="HR",
        )
        self.assertFalse(res["relocked"])
        read_eng.connect.assert_not_called()
        self.assertEqual(write_eng.begin.call_count, 1)
        self.assertEqual(wconn.execute.call_count, 4)

        # Locked day MUST fail closed for BOTH HR and FOUNDER (no silent unlock/relock).
        for role in ("HR", "FOUNDER"):
            lk_weng = MagicMock()
            lk_wconn = lk_weng.begin.return_value.__enter__.return_value
            lk_p = MagicMock()
            lk_p.scalar_one_or_none.return_value = "OPEN"
            lk_v = MagicMock()
            lk_v.scalar_one.return_value = 5
            lk_l = MagicMock()
            lk_l.scalar_one.return_value = True
            lk_wconn.execute.side_effect = [lk_p, lk_v, lk_l]
            with self.assertRaises(ValueError):
                add_schedule_shift_synced(
                    lk_weng,
                    read_eng,
                    branch_code="CN1",
                    attendance_date=datetime.date(2026, 12, 28),
                    shift_code="CN1_DP_CD",
                    employee_code="PMK00036",
                    actor_email=f"{role.lower()}@pmk.local",
                    actor_role=role,
                )
            self.assertEqual(lk_wconn.execute.call_count, 3)

            lk_weng2 = MagicMock()
            lk_wconn2 = lk_weng2.begin.return_value.__enter__.return_value
            lk_p2 = MagicMock()
            lk_p2.scalar_one_or_none.return_value = "OPEN"
            lk_m2 = MagicMock()
            lk_m2.mappings.return_value.first.return_value = {
                "assignmentId": 123, "branchCode": "CN1", "existingNote": "keep", "isLocked": True,
            }
            lk_wconn2.execute.side_effect = [lk_p2, lk_m2]
            self.assertFalse(
                sync_schedule_cell_flags_from_review(
                    lk_weng2,
                    read_eng,
                    employee_code="PMK00036",
                    attendance_date=datetime.date(2026, 12, 28),
                    shift_code="CN1_DP_CD",
                    allow_early=True,
                    allow_late=False,
                    extra_shift_flag=True,
                    note="sync test",
                    actor_email=f"{role.lower()}@pmk.local",
                    actor_role=role,
                    preserve_note=True,
                )
            )
            self.assertEqual(lk_wconn2.execute.call_count, 2)

    def test_prelim_review_and_modal_templates_have_compact_layout_and_dept_select(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        pr_html = (root / "app/templates/prelim_review.html").read_text(encoding="utf-8")
        modal_html = (root / "app/templates/partials/prelim_edit_modal.html").read_text(encoding="utf-8")
        self.assertIn("pr-act-top", pr_html)
        self.assertIn("pr-act-bot", pr_html)
        self.assertIn("/api/duyet-cong/edit-modal-add-shift", modal_html)
        self.assertIn("optgroup", modal_html)
        self.assertIn("data-pr-modal-capture", modal_html)
        self.assertIn("data-pr-modal-pin", modal_html)
        self.assertIn("data-pr-modal-close", modal_html)
        # Section 3 (add shift) MUST sit above the Hủy / Lưu nháp footer.
        self.assertLess(modal_html.index("pr-mp-add-shift"), modal_html.index("pr-modal-foot"))
        # First submit button inside pr-modal-form MUST be save_draft so Enter never triggers APPROVE or add-shift.
        form_html = modal_html.split('class="pr-modal-form"', 1)[1]
        first_submit_idx = form_html.index('type="submit"')
        self.assertIn('value="save_draft"', form_html[first_submit_idx : first_submit_idx + 80])
        self.assertLess(first_submit_idx, form_html.index('formaction="/api/duyet-cong/edit-modal-add-shift"'))
        self.assertIn('data-decision="APPROVED"', form_html)
        self.assertIn("pr-mp-decide-btn", form_html)
        self.assertNotIn("style=", pr_html)
        self.assertNotIn("style=", modal_html)

    def test_round3_add_shift_locked_month_redirects_without_500(self) -> None:
        from app.auth import PortalUser, get_current_user, make_csrf_token
        from app.config import get_settings
        from app.main import create_app, require_writes_enabled

        app = create_app()
        user = PortalUser(
            email="hr@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        settings = get_settings()
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[require_writes_enabled] = lambda: None
        try:
            client = TestClient(app)
            csrf = make_csrf_token(user, settings)
            with (
                patch("app.main.get_engine", return_value=MagicMock()),
                patch("app.main.get_write_engine", return_value=MagicMock()),
                patch(
                    "app.db.add_schedule_shift_synced",
                    side_effect=ValueError("Tháng lương 12/2026 đã khóa cứng (LOCKED)."),
                ),
            ):
                resp = client.post(
                    "/api/duyet-cong/edit-modal-add-shift",
                    data={
                        "csrf_token": csrf,
                        "employee_code": "PMK00001",
                        "branch_code": "CN1",
                        "attendance_date": "2026-12-28",
                        "new_shift_code": "CN1_SH_Ca1",
                        "return_to": "/duyet-cong/so-bo",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(resp.status_code, 303)
            self.assertIn("LOCKED", resp.headers["location"])
        finally:
            app.dependency_overrides.clear()

    def test_round3_approve_all_good_forwards_cf_filters(self) -> None:
        from app.auth import PortalUser, get_current_user, make_csrf_token
        from app.config import get_settings
        from app.main import create_app, require_writes_enabled

        app = create_app()
        user = PortalUser(
            email="hr@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        settings = get_settings()
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[require_writes_enabled] = lambda: None
        try:
            client = TestClient(app)
            csrf = make_csrf_token(user, settings)
            with (
                patch("app.main.get_engine", return_value=MagicMock()),
                patch("app.main.get_write_engine", return_value=MagicMock()),
                patch(
                    "app.main.fetch_prelim_review",
                    return_value={"rows": [], "counts": {}},
                ) as mock_fetch,
                patch(
                    "app.main.bulk_approve_attendance_decisions",
                    return_value={"approvedCount": 0, "skippedCount": 0},
                ),
            ):
                resp = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={
                        "csrf_token": csrf,
                        "approve_all_good": "1",
                        "tab": "good",
                        "group": "BAN_HANG",
                        "cf_deptName": "Sảnh",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(resp.status_code, 303)
            self.assertEqual(mock_fetch.call_args.kwargs["col_filters"], {"deptName": ["Sảnh"]})
        finally:
            app.dependency_overrides.clear()

    def test_round3_approve_all_good_skips_unlocked_days(self) -> None:
        from app.auth import PortalUser, get_current_user, make_csrf_token
        from app.config import get_settings
        from app.main import create_app, require_writes_enabled

        app = create_app()
        user = PortalUser(
            email="hr@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        settings = get_settings()
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[require_writes_enabled] = lambda: None
        try:
            client = TestClient(app)
            csrf = make_csrf_token(user, settings)
            with (
                patch("app.main.get_engine", return_value=MagicMock()),
                patch("app.main.get_write_engine", return_value=MagicMock()),
                patch(
                    "app.main.fetch_prelim_review",
                    return_value={
                        "rows": [
                            {
                                "employeeCode": "PMK00001",
                                "branchCode": "CN1",
                                "workBranchCode": "CN2",
                                "attendanceDate": datetime.date(2026, 12, 28),
                                "shiftCode": "CN2_SH_Ca1",
                                "decisionId": 10,
                                "decisionStatus": "DRAFT",
                            },
                            {
                                "employeeCode": "PMK00002",
                                "branchCode": "CN2",
                                "workBranchCode": "CN1",
                                "attendanceDate": datetime.date(2026, 12, 29),
                                "shiftCode": "CN1_SH_Ca1",
                                "decisionId": 20,
                                "decisionStatus": "DRAFT",
                            },
                        ],
                        "counts": {},
                    },
                ),
                patch(
                    "app.db.is_schedule_day_locked",
                    side_effect=lambda _eng, *, branch_code, attendance_date: branch_code == "CN1",
                ),
                patch(
                    "app.main.bulk_approve_attendance_decisions",
                    return_value={"approvedCount": 1, "skippedCount": 0},
                ) as mock_bulk,
            ):
                resp = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={
                        "csrf_token": csrf,
                        "approve_all_good": "1",
                        "tab": "good",
                        "group": "ALL",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(resp.status_code, 303)
            # Lock check MUST use workBranchCode (CN1 for decision 20), not home branchCode (CN2).
            self.assertEqual(mock_bulk.call_args.kwargs["decision_ids"], [20])
        finally:
            app.dependency_overrides.clear()

    def test_round3_blank_prelim_note_preserves_existing_lich_note(self) -> None:
        from app.db import _sync_schedule_cell_flags_in_conn

        conn = MagicMock()
        period_res = MagicMock()
        period_res.scalar_one_or_none.return_value = "OPEN"
        match_res = MagicMock()
        match_res.mappings.return_value.first.return_value = {
            "assignmentId": 42,
            "branchCode": "CN1",
            "existingNote": "Ghi chú HR cũ trên lịch",
            "isLocked": False,
        }
        conn.execute.side_effect = [period_res, match_res, MagicMock()]
        synced = _sync_schedule_cell_flags_in_conn(
            conn,
            employee_code="PMK00001",
            attendance_date=datetime.date(2026, 12, 28),
            shift_code="CN1_SH_Ca1",
            allow_early=True,
            allow_late=False,
            extra_shift_flag=False,
            note="   ",
            actor_email="hr@pmkfoods.local",
            actor_role="HR",
            preserve_note=False,
        )
        self.assertTrue(synced)
        update_params = conn.execute.call_args_list[2].args[1]
        self.assertEqual(update_params["note"], "Ghi chú HR cũ trên lịch")

    def test_round4_preserve_flags_keeps_existing_early_late(self) -> None:
        from app.db import _sync_schedule_cell_flags_in_conn

        conn = MagicMock()
        period_res = MagicMock()
        period_res.scalar_one_or_none.return_value = "OPEN"
        match_res = MagicMock()
        match_res.mappings.return_value.first.return_value = {
            "assignmentId": 42,
            "branchCode": "CN1",
            "existingNote": "HR note",
            "existingAllowEarly": True,
            "existingAllowLate": False,
            "existingExtraShift": True,
            "isLocked": False,
        }
        conn.execute.side_effect = [period_res, match_res, MagicMock()]
        synced = _sync_schedule_cell_flags_in_conn(
            conn,
            employee_code="PMK00001",
            attendance_date=datetime.date(2026, 12, 28),
            shift_code="CN1_SH_Ca1",
            allow_early=False,
            allow_late=False,
            extra_shift_flag=False,
            note="Ca PS",
            actor_email="hr@pmkfoods.local",
            actor_role="HR",
            preserve_note=True,
            preserve_flags=True,
        )
        self.assertTrue(synced)
        update_params = conn.execute.call_args_list[2].args[1]
        self.assertTrue(update_params["ae"])
        self.assertFalse(update_params["al"])
        self.assertTrue(update_params["ex"])
        self.assertEqual(update_params["note"], "HR note")

    def test_round5_record_decision_and_sync_savepoint_and_auto_approve(self) -> None:
        from sqlalchemy.exc import DBAPIError

        from app.db import record_attendance_decision_and_sync

        # 1. auto_approve=True calls record -> approve -> sync in one transaction.
        weng = MagicMock()
        wconn = weng.begin.return_value.__enter__.return_value
        rec_res = MagicMock()
        rec_res.mappings.return_value.one.return_value = {"decisionId": 77, "revision": 2}
        wconn.execute.side_effect = [rec_res, MagicMock()]
        with patch("app.db._sync_schedule_cell_flags_in_conn", return_value=True) as mock_sync:
            saved, synced = record_attendance_decision_and_sync(
                weng,
                employee_code="PMK00001",
                attendance_date=datetime.date(2026, 12, 28),
                shift_code="CN1_SH_Ca1",
                expected_rev=1,
                allow_early=True,
                allow_late=False,
                extra_shift=False,
                note="ok",
                actor_email="founder@pmkfoods.local",
                actor_role="FOUNDER",
                auto_approve=True,
                preserve_note=True,
                preserve_flags=True,
            )
        self.assertEqual(saved["decisionId"], 77)
        self.assertTrue(synced)
        self.assertEqual(wconn.execute.call_count, 2)
        mock_sync.assert_called_once()
        self.assertTrue(mock_sync.call_args.kwargs["preserve_flags"])

        # 2. A DBAPIError inside /lich sync is caught by the SAVEPOINT without losing the decision.
        weng2 = MagicMock()
        wconn2 = weng2.begin.return_value.__enter__.return_value
        rec_res2 = MagicMock()
        rec_res2.mappings.return_value.one.return_value = {"decisionId": 88, "revision": 1}
        wconn2.execute.side_effect = [rec_res2]
        with patch(
            "app.db._sync_schedule_cell_flags_in_conn",
            side_effect=DBAPIError("stmt", {}, Exception("locked version")),
        ):
            saved2, synced2 = record_attendance_decision_and_sync(
                weng2,
                employee_code="PMK00001",
                attendance_date=datetime.date(2026, 12, 28),
                shift_code="CN1_SH_Ca1",
                expected_rev=None,
                allow_early=False,
                allow_late=False,
                extra_shift=False,
                note="draft",
                actor_email="hr@pmkfoods.local",
                actor_role="HR",
            )
        self.assertEqual(saved2["decisionId"], 88)
        self.assertFalse(synced2)
        wconn2.begin_nested.assert_called_once()

    def test_round4_live_pg_vw_schedule_matrix_sync_query_columns(self) -> None:
        import os

        if os.environ.get("REQUIRE_LIVE_PG") != "1":
            self.skipTest("Requires live PG18")
        from sqlalchemy import create_engine, text

        ro_url = os.environ.get(
            "HR_PORTAL_TEST_PG_URL",
            "postgresql+psycopg2://hr_portal_ro@127.0.0.1:5436/pmk_hr_local",
        )
        eng = create_engine(ro_url, future=True)
        with eng.connect() as conn:
            conn.execute(
                text(
                    """
                    SELECT m."assignmentId", m."branchCode",
                           COALESCE(m."note", '') AS "existingNote",
                           COALESCE(m."allowEarly", FALSE) AS "existingAllowEarly",
                           COALESCE(m."allowLate", FALSE) AS "existingAllowLate",
                           COALESCE(m."extraShiftFlag", FALSE) AS "existingExtraShift"
                    FROM hr."vwScheduleMatrix" m
                    WHERE m."versionStatus" = 'PUBLISHED'
                    LIMIT 1
                    """
                )
            ).first()

    def test_round3_alias_honorific_fallback_does_not_cross_branches(self) -> None:
        from app.drive_import import match_rows_against_aliases

        aliases = [
            {
                "employeeCode": "PMK00001",
                "displayName": "Nguyễn Văn Hùng",
                "aliasRaw": "A Hùng",
                "aliasKey": "a hung",
                "branchCode": "CN1",
            },
            {
                "employeeCode": "PMK00002",
                "displayName": "Trần Văn Bình",
                "aliasRaw": "A Bình",
                "aliasKey": "a binh",
                "branchCode": "CN2",
                "employeeBranchCode": "CN1",
            },
        ]
        rows = [
            {
                "branchRaw": "CN2",
                "shiftCode": "CN2_SH_Ca1",
                "workDate": "2026-12-28",
                "employeeRaw": "Anh Hùng",
                "employeeKey": "anh hung",
                "sourceFile": "test.xlsx",
            },
            {
                "branchRaw": "CN2",
                "shiftCode": "CN2_SH_Ca1",
                "workDate": "2026-12-28",
                "employeeRaw": "A Hùng",
                "employeeKey": "a hung",
                "sourceFile": "test.xlsx",
            },
            {
                "branchRaw": "CN1",
                "shiftCode": "CN1_SH_Ca1",
                "workDate": "2026-12-28",
                "employeeRaw": "A Bình",
                "employeeKey": "a binh",
                "sourceFile": "test.xlsx",
            },
        ]
        matched, unresolved = match_rows_against_aliases(rows, aliases)
        self.assertEqual(matched, [])
        self.assertEqual(len(unresolved), 3)

    def test_round3_mig091_fnshiftkey_blocks_cross_variant_draft_over_approved(self) -> None:
        import os

        if os.environ.get("REQUIRE_LIVE_PG") != "1":
            self.skipTest("Requires live PG18")
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import DBAPIError

        ro_url = os.environ.get(
            "HR_PORTAL_TEST_PG_URL",
            "postgresql+psycopg2://hr_portal_ro@127.0.0.1:5436/pmk_hr_local",
        )
        rw_url = os.environ.get(
            "HR_PORTAL_TEST_PG_RW_URL",
            "postgresql+psycopg2://hr_portal_rw@127.0.0.1:5436/pmk_hr_local",
        )
        ro_eng = create_engine(ro_url, future=True)
        with ro_eng.connect() as rconn:
            emp_row = rconn.execute(
                text('SELECT "employeeCode" FROM hr."vwEmployeeCurrent" ORDER BY "employeeCode" LIMIT 1')
            ).first()
        self.assertIsNotNone(emp_row)
        emp = str(emp_row[0])
        eng = create_engine(rw_url, future=True)
        with eng.connect() as conn:
            tx = conn.begin()
            try:
                rec = conn.execute(
                    text(
                        """
                        SELECT * FROM hr."fnRecordAttendanceDecision"(
                            :emp, DATE '2028-03-06', 'CN3_KHO_CĐ', NULL,
                            FALSE, FALSE, FALSE, 'seed', 'hr@pmkfoods.local', 'HR'
                        )
                        """
                    ),
                    {"emp": emp},
                ).mappings().one()
                conn.execute(
                    text(
                        """
                        SELECT * FROM hr."fnApproveAttendanceDecision"(
                            :did, 'APPROVE', 'founder@pmkfoods.local', 'FOUNDER'
                        )
                        """
                    ),
                    {"did": int(rec["decisionId"])},
                )
                with self.assertRaises(DBAPIError):
                    conn.execute(
                        text(
                            """
                            SELECT * FROM hr."fnRecordAttendanceDecision"(
                                :emp, DATE '2028-03-06', 'CN3_KHO_CD', NULL,
                                TRUE, FALSE, FALSE, 'shadow attempt', 'hr@pmkfoods.local', 'HR'
                            )
                            """
                        ),
                        {"emp": emp},
                    )
            finally:
                tx.rollback()


if __name__ == "__main__":
    unittest.main()

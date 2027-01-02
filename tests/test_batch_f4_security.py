"""Regression tests for B4-1 security fixes (M3-145 CSV RBAC, M3-146 approve_all_pending filters)."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.auth import PortalUser, get_current_user, make_csrf_token
from app.config import get_settings
from app.main import create_app, get_engine, get_write_engine, require_writes_enabled


class BatchF4SecurityTests(unittest.TestCase):
    def test_m3_145_auditor_cannot_export_prelim_csv(self) -> None:
        app = create_app()
        auditor = PortalUser(
            email="auditor@pmkfoods.local",
            role_code="AUDITOR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        app.dependency_overrides[get_current_user] = lambda: auditor
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        try:
            client = TestClient(app)
            resp = client.get("/duyet-cong/so-bo/export.csv")
            self.assertEqual(resp.status_code, 403)
        finally:
            app.dependency_overrides.clear()

    def test_m3_145_csv_export_forwards_cf_filters_and_rejects_bad_dates(self) -> None:
        app = create_app()
        hr = PortalUser(
            email="hr@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        app.dependency_overrides[get_current_user] = lambda: hr
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        try:
            client = TestClient(app)
            with patch(
                "app.main.fetch_prelim_review",
                return_value={"rows": [], "counts": {}},
            ) as mock_fetch:
                ok = client.get("/duyet-cong/so-bo/export.csv?tab=attention&exc=missing&cf_deptName=Kho")
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(mock_fetch.call_args.kwargs["exc"], "missing")
            self.assertEqual(mock_fetch.call_args.kwargs["col_filters"], {"deptName": ["Kho"]})

            bad = client.get("/duyet-cong/so-bo/export.csv?date_from=not-a-date")
            self.assertEqual(bad.status_code, 400)
        finally:
            app.dependency_overrides.clear()

    def test_m3_146_approve_all_pending_respects_tab_exc_and_cf_filters(self) -> None:
        app = create_app()
        hr = PortalUser(
            email="hr@pmkfoods.local",
            role_code="HR",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        settings = get_settings()
        app.dependency_overrides[get_current_user] = lambda: hr
        app.dependency_overrides[require_writes_enabled] = lambda: None
        app.dependency_overrides[get_engine] = lambda: MagicMock()
        app.dependency_overrides[get_write_engine] = lambda: MagicMock()
        try:
            client = TestClient(app)
            csrf = make_csrf_token(hr, settings)
            with (
                patch(
                    "app.main.fetch_pending_decision_ids",
                    return_value=[101, 103],
                ) as mock_fetch,
                patch(
                    "app.main.bulk_approve_attendance_decisions",
                    return_value={"approvedCount": 2, "skippedCount": 0},
                ) as mock_bulk,
            ):
                resp = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={
                        "csrf_token": csrf,
                        "approve_all_pending": "1",
                        "tab": "attention",
                        "group": "BAN_HANG",
                        "exc": "missing",
                        "q": "PMK00001",
                        "cf_deptName": "Sảnh",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(resp.status_code, 303)
            self.assertEqual(mock_fetch.call_args.kwargs["tab"], "attention")
            self.assertEqual(mock_fetch.call_args.kwargs["exc"], "missing")
            self.assertEqual(mock_fetch.call_args.kwargs["query"], "PMK00001")
            self.assertEqual(mock_fetch.call_args.kwargs["col_filters"], {"deptName": ["Sảnh"]})
            self.assertEqual(mock_bulk.call_args.kwargs["decision_ids"], [101, 103])
        finally:
            app.dependency_overrides.clear()

    def test_m3_146_fetch_pending_decision_ids_filters_without_limit(self) -> None:
        import datetime

        from app.db import fetch_pending_decision_ids

        executed: list[tuple[str, dict[str, object]]] = []

        class _FakeResult:
            def __init__(self, sql: str) -> None:
                self._sql = sql

            def scalar_one_or_none(self) -> object:
                if "vwPayrollPeriodStatus" in self._sql:
                    return datetime.date(2026, 12, 1)
                return None

            def fetchall(self) -> list[tuple[int]]:
                return [(101,), (103,)]

        class _FakeConn:
            def __enter__(self) -> _FakeConn:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def execute(self, stmt: object, params: dict[str, object] | None = None) -> _FakeResult:
                sql_str = str(stmt)
                if params is not None:
                    executed.append((sql_str, params))
                return _FakeResult(sql_str)

        class _FakeEngine:
            def connect(self) -> _FakeConn:
                return _FakeConn()

        ids = fetch_pending_decision_ids(
            _FakeEngine(),  # type: ignore[arg-type]
            tab="attention",
            group="BAN_HANG",
            exc="missing",
            branch_code=["CN1"],
            query="PMK00001",
            col_filters={"deptName": ["Sảnh", "__EMPTY__"]},
        )
        self.assertEqual(ids, [101, 103])
        self.assertEqual(len(executed), 1)
        sql, params = executed[0]
        self.assertNotIn("LIMIT", sql.upper())
        self.assertIn('"needsAttention" = TRUE', sql)
        self.assertIn('"punchStatusFlag" IN (\'Missing Punch\', \'Missing All Punches\')', sql)
        self.assertIn('"scheduleGroup" = :sg', sql)
        self.assertIn('"branchCode" = ANY(:bc)', sql)
        self.assertIn('"attendanceDate" >= :d0', sql)
        self.assertIn('"attendanceDate" <= :d1', sql)
        self.assertEqual(params["d0"], datetime.date(2026, 12, 1))
        self.assertEqual(params["d1"], datetime.date(2026, 12, 31))
        self.assertIn('"deptName" IS NULL', sql)
        self.assertIn('CAST("deptName" AS TEXT) = ANY(:cf_0)', sql)
        self.assertEqual(params["cf_0"], ["Sảnh"])

        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), tab="bogus")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), exc="bogus")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), tab="all", exc="missing")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), branch_code=["CN99"])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), branch_code=[",,,"])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), col_filters={"badCol": ["x"]})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            fetch_pending_decision_ids(_FakeEngine(), col_filters={"passReason": ["x"]})  # type: ignore[arg-type]

    def test_m3_146_approve_all_pending_enforces_team_scope_and_rejects_bad_filters(self) -> None:
        app = create_app()
        approver = PortalUser(
            email="bh@pmkfoods.local",
            role_code="APPROVER_BAN_HANG",
            auth_source="DEV_LOCAL",
            employee_code=None,
        )
        settings = get_settings()
        app.dependency_overrides[get_current_user] = lambda: approver
        app.dependency_overrides[require_writes_enabled] = lambda: None
        try:
            client = TestClient(app)
            csrf = make_csrf_token(approver, settings)
            with (
                patch("app.main.get_engine", return_value=MagicMock()),
                patch("app.main.get_write_engine", return_value=MagicMock()),
                patch("app.main.fetch_pending_decision_ids", return_value=[]) as mock_fetch,
                patch(
                    "app.main.bulk_approve_attendance_decisions",
                    return_value={"approvedCount": 0, "skippedCount": 0},
                ),
            ):
                resp = client.post(
                    "/api/duyet-cong/approve-bulk",
                    data={
                        "csrf_token": csrf,
                        "approve_all_pending": "1",
                        "tab": "all",
                        "group": "KHO_HANG",
                    },
                    follow_redirects=False,
                )
            self.assertEqual(resp.status_code, 303)
            self.assertEqual(mock_fetch.call_args.kwargs["group"], "BAN_HANG")

            with (
                patch("app.main.get_engine", return_value=MagicMock()),
                patch("app.main.get_write_engine", return_value=MagicMock()),
                patch("app.main.bulk_approve_attendance_decisions") as mock_bulk_bad,
            ):
                for bad_data in (
                    {"tab": "invalid_tab", "group": "BAN_HANG"},
                    {"tab": "all", "group": ""},
                    {"tab": "all", "exc": "missing"},
                    {"tab": "all", "branch": "CN99"},
                    {"tab": "all", "cf_badCol": "x"},
                    {"tab": "all", "cf_deptName": ""},
                ):
                    payload = {"csrf_token": csrf, "approve_all_pending": "1", **bad_data}
                    bad = client.post("/api/duyet-cong/approve-bulk", data=payload, follow_redirects=False)
                    self.assertEqual(bad.status_code, 400, msg=f"Expected 400 for {bad_data}")
                mock_bulk_bad.assert_not_called()
        finally:
            app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()

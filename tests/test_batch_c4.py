"""Tests for Batch C4 (lazy header filter dropdowns on /duyet-cong/so-bo)."""

from __future__ import annotations

import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app.auth import PortalUser, get_current_user
from app.db import get_engine
from app.main import create_app


class BatchC4LazyFiltersTests(unittest.TestCase):
    def test_partial_filter_options_forces_team_scope_and_escapes_html(self) -> None:
        app = create_app()
        app.dependency_overrides[get_current_user] = lambda: PortalUser(
            email="bh@pmk.local", role_code="APPROVER_BAN_HANG", auth_source="PIN"
        )
        app.dependency_overrides[get_engine] = lambda: mock.MagicMock()
        client = TestClient(app)
        with mock.patch(
            "app.main.fetch_prelim_review",
            return_value={"filter_options": {"branchCode": ["CN1", '<script>alert(1)</script>']}},
        ) as mocked:
            resp = client.get("/partials/duyet-cong/filter-options?col=branchCode&group=ALL")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mocked.call_args.kwargs["group"], "BAN_HANG")
        self.assertEqual(mocked.call_args.kwargs["include_filter_options"], True)
        self.assertIn('value="CN1"', resp.text)
        self.assertNotIn("<script>", resp.text)
        self.assertIn("&lt;script&gt;", resp.text)

    def test_partial_filter_options_rejects_unknown_column(self) -> None:
        app = create_app()
        app.dependency_overrides[get_current_user] = lambda: PortalUser(
            email="hr@pmk.local", role_code="HR", auth_source="PIN"
        )
        app.dependency_overrides[get_engine] = lambda: mock.MagicMock()
        client = TestClient(app)
        resp = client.get("/partials/duyet-cong/filter-options?col=drop_table")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.text, "")


if __name__ == "__main__":
    unittest.main()

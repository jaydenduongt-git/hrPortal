"""Regression tests for Perf P1 (single-pass MATERIALIZED CTE) and P2 (GZipMiddleware)."""
from __future__ import annotations

import datetime
import unittest

import psycopg2
from fastapi.testclient import TestClient

from app.auth import PortalUser, get_current_user
from app.db import fetch_prelim_review, get_engine
from app.main import create_app


class PerfP1P2Tests(unittest.TestCase):
    def _skip_if_no_pg(self) -> None:
        try:
            conn = psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", user="hr_portal_ro", connect_timeout=2)
            conn.close()
        except psycopg2.OperationalError as exc:
            self.skipTest(f"Local PG 18 not reachable: {exc}")

    def test_gzip_middleware_compresses_large_html(self) -> None:
        self._skip_if_no_pg()
        app = create_app()
        fake_user = PortalUser(
            email="founder@pmk.vn",
            role_code="FOUNDER",
            auth_source="test",
            employee_code=None,
        )
        app.dependency_overrides[get_current_user] = lambda: fake_user
        with TestClient(app) as client:
            resp = client.get("/duyet-cong/so-bo?tab=attention&group=ALL", headers={"Accept-Encoding": "gzip"})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("content-encoding"), "gzip")

    def test_fetch_prelim_review_single_pass_handles_zero_rows_order_and_filter_opts(self) -> None:
        self._skip_if_no_pg()
        eng = get_engine()
        empty = fetch_prelim_review(
            eng,
            tab="attention",
            date_from=datetime.date(2026, 12, 1),
            date_to=datetime.date(2026, 12, 31),
            query="__NO_SUCH_EMPLOYEE_ZZZ__",
            filter_col_keys=["branchCode"],
            include_filter_options=True,
        )
        self.assertEqual(empty["rows"], [])
        self.assertGreater(empty["counts"]["total"], 0)
        self.assertEqual(empty["filter_options"]["branchCode"], [])

        with_opts = fetch_prelim_review(
            eng,
            tab="attention",
            date_from=datetime.date(2026, 12, 1),
            date_to=datetime.date(2026, 12, 31),
            sort_by="attendanceDate",
            sort_dir="desc",
            filter_col_keys=["branchCode"],
            include_filter_options=True,
            limit=20,
        )
        self.assertLessEqual(len(with_opts["rows"]), 20)
        dates = [r["attendanceDate"] for r in with_opts["rows"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertNotIn("__rn", with_opts["rows"][0])
        self.assertIn("branchCode", with_opts["filter_options"])
        self.assertGreater(len(with_opts["filter_options"]["branchCode"]), 0)
        self.assertEqual(empty["counts"]["total"], with_opts["counts"]["total"])

    def test_csrf_token_is_masked_per_response_and_rejects_unmasked_or_tampered(self) -> None:
        from unittest import mock

        from fastapi import HTTPException

        from app.auth import _raw_csrf_digest, make_csrf_token, verify_csrf
        from app.config import Settings

        settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", csrf_secret="test-csrf-secret")
        user = PortalUser(email="founder@pmk.vn", role_code="FOUNDER", auth_source="test", employee_code=None)
        t1 = make_csrf_token(user, settings)
        t2 = make_csrf_token(user, settings)
        self.assertNotEqual(t1, t2)
        self.assertEqual(len(t1), 128)
        self.assertEqual(len(t2), 128)

        req = mock.MagicMock()
        req.headers = {}
        verify_csrf(req, user, settings, form_token=t1)
        verify_csrf(req, user, settings, form_token=t2)

        raw_unmasked = _raw_csrf_digest(user, settings).hex()
        tampered = ("0" if t1[0] != "0" else "1") + t1[1:]
        for bad in ("", "not-hex", raw_unmasked, tampered):
            with self.assertRaises(HTTPException) as ctx:
                verify_csrf(req, user, settings, form_token=bad)
            self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()

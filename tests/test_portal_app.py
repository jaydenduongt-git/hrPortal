"""Week 3 tests for hrPortal read-only FastAPI/Jinja2/HTMX app, RBAC, and security."""

from __future__ import annotations

import hashlib
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg2
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db import WORKHOURS_SORT, _resolve_order_by, parse_open_paths
from app.main import create_app, sanitize_csv_cell, sanitize_return_to

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
HTMX_PATH = APP_DIR / "static" / "vendor" / "htmx.min.js"
EXPECTED_HTMX_SHA256 = "e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447"


class PortalStartupSecurityTests(unittest.TestCase):
    def test_dev_auth_refuses_k_service_even_when_empty(self) -> None:
        settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1")
        with patch.dict(os.environ, {"K_SERVICE": ""}, clear=False):
            with self.assertRaisesRegex(RuntimeError, "K_SERVICE"):
                settings.validate_startup_security()

    def test_dev_auth_refuses_non_local_env(self) -> None:
        settings = Settings(auth_mode="dev", app_env="staging", bind_host="127.0.0.1")
        env = {k: v for k, v in os.environ.items() if k != "K_SERVICE"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "APP_ENV"):
                settings.validate_startup_security()

    def test_dev_auth_refuses_non_loopback_bind_host(self) -> None:
        settings = Settings(auth_mode="dev", app_env="local", bind_host="0.0.0.0")
        env = {k: v for k, v in os.environ.items() if k != "K_SERVICE"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, "non-loopback"):
                settings.validate_startup_security()

    def test_iap_auth_refuses_missing_audience(self) -> None:
        settings = Settings(auth_mode="iap", app_env="prod", iap_expected_audience="   ")
        with self.assertRaisesRegex(RuntimeError, "IAP_EXPECTED_AUDIENCE"):
            settings.validate_startup_security()

    def test_local_dev_writes_refused_outside_local_loopback_or_iap(self) -> None:
        s1 = Settings(auth_mode="dev", app_env="staging", bind_host="127.0.0.1", allow_local_dev_writes=True)
        with self.assertRaises(RuntimeError):
            s1.validate_startup_security()
        s2 = Settings(auth_mode="iap", app_env="prod", iap_expected_audience="aud", csrf_secret="test-csrf-secret", session_secret="test-session-secret", allow_local_dev_writes=True)
        with self.assertRaisesRegex(RuntimeError, "ALLOW_LOCAL_DEV_WRITES"):
            s2.validate_startup_security()

    def test_functional_rbac_and_write_fail_closed(self) -> None:
        app = create_app()
        # Default DevAuth has allow_local_dev_writes=False -> POST returns 503
        with patch("app.auth.get_settings", return_value=Settings(dev_user_role="HR", allow_local_dev_writes=False)):
            app.dependency_overrides[get_settings] = lambda: Settings(dev_user_role="HR", allow_local_dev_writes=False)
            c = TestClient(app)
            r = c.post(
                "/api/punches/propose",
                data={"employee_code": "PMK00165", "attendance_date": "2026-12-19", "action_code": "ADD", "new_time": "08:30", "reason_code": "OTHER"},
            )
            self.assertEqual(r.status_code, 503)

        # AUDITOR can read /adjustments? No DB needed for 403 check on mutating route!
        # Pass a valid CSRF token so the 403 assertion proves RBAC (not missing CSRF).
        from app.auth import PortalUser, make_csrf_token

        def _csrf_for(role: str, s: Settings) -> str:
            u = PortalUser(email=s.dev_user_email, role_code=role, auth_source="test", employee_code=None)
            return make_csrf_token(u, s)

        from unittest import mock

        s_aud = Settings(dev_user_role="AUDITOR", allow_local_dev_writes=True)
        app.dependency_overrides[get_settings] = lambda: s_aud
        c2 = TestClient(app)
        with (
            mock.patch("app.main.propose_punch_adjustment") as mock_prop,
            mock.patch("app.main.decide_punch_adjustment") as mock_dec,
        ):
            r_aud = c2.post(
                "/api/punches/propose",
                data={"csrf_token": _csrf_for("AUDITOR", s_aud), "employee_code": "PMK00165", "attendance_date": "2026-12-19", "action_code": "ADD", "new_time": "08:30", "reason_code": "OTHER"},
            )
            self.assertEqual(r_aud.status_code, 403)
            self.assertNotIn("CSRF", r_aud.text)
            # HR cannot call /api/punches/decide (maker-checker)
            s_hr = Settings(dev_user_role="HR", allow_local_dev_writes=True)
            app.dependency_overrides[get_settings] = lambda: s_hr
            r_hr = c2.post(
                "/api/punches/decide",
                data={"csrf_token": _csrf_for("HR", s_hr), "adjustment_key": "00000000-0000-0000-0000-000000000001", "expected_revision": "1", "decision": "APPROVED"},
            )
            self.assertEqual(r_hr.status_code, 403)
            self.assertNotIn("CSRF", r_hr.text)
            # OPS_PAYROLL cannot call /api/punches/propose (maker-checker)
            s_ops = Settings(dev_user_role="OPS_PAYROLL", allow_local_dev_writes=True)
            app.dependency_overrides[get_settings] = lambda: s_ops
            r_ops = c2.post(
                "/api/punches/propose",
                data={"csrf_token": _csrf_for("OPS_PAYROLL", s_ops), "employee_code": "PMK00165", "attendance_date": "2026-12-19", "action_code": "ADD", "new_time": "08:30", "reason_code": "OTHER"},
            )
            self.assertEqual(r_ops.status_code, 403)
            self.assertNotIn("CSRF", r_ops.text)
            # Missing CSRF token -> 403 even when role has permission & writes enabled
            app.dependency_overrides[get_settings] = lambda: s_hr
            self.assertEqual(
                c2.post(
                    "/api/punches/propose",
                    data={"employee_code": "PMK00165", "attendance_date": "2026-12-19", "action_code": "ADD", "new_time": "08:30", "reason_code": "OTHER"},
                ).status_code,
                403,
            )
            mock_prop.assert_not_called()
            mock_dec.assert_not_called()
        app.dependency_overrides.clear()


class PortalStaticBoundaryTests(unittest.TestCase):
    def test_app_never_imports_payroll_or_ingest(self) -> None:
        for py_file in APP_DIR.rglob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertNotRegex(src, r"^\s*(?:from|import)\s+(?:payroll|ingest)\b", f"Forbidden import in {py_file}")

    def test_app_sql_references_only_vw_and_fn_objects_no_core_or_pii(self) -> None:
        db_src = (APP_DIR / "db.py").read_text(encoding="utf-8")
        refs = re.findall(r'hr\."([^"]+)"', db_src)
        self.assertGreaterEqual(len(refs), 10)
        for name in refs:
            self.assertTrue(
                name.startswith("vw") or name.startswith("fn"),
                f"app/db.py must only query vw* views or call fn* RPCs, found: {name}",
            )
            self.assertNotIn("pii", name.lower())
            self.assertNotIn("core", name.lower())

    def test_vendored_htmx_sha256_matches_pin(self) -> None:
        digest = hashlib.sha256(HTMX_PATH.read_bytes()).hexdigest()
        self.assertEqual(digest, EXPECTED_HTMX_SHA256)

    def test_sort_allowlist_blocks_sql_injection(self) -> None:
        key, direction, sql = _resolve_order_by(
            "date; DROP TABLE hr.\"corePunch\";--",
            "asc; DELETE",
            WORKHOURS_SORT,
            "date",
            "desc",
            '"employeeCode" ASC',
        )
        self.assertEqual(key, "date")
        self.assertEqual(direction, "desc")
        self.assertEqual(sql, '"attendanceDate" DESC, "employeeCode" ASC')
        k2, d2, sql2 = _resolve_order_by("work", "asc", WORKHOURS_SORT, "date", "desc", '"employeeCode" ASC')
        self.assertEqual((k2, d2), ("work", "asc"))
        self.assertEqual(sql2, '"totalWorkingMin" ASC, "employeeCode" ASC')

    def test_return_to_blocks_open_redirects_and_allows_internal(self) -> None:
        self.assertEqual(sanitize_return_to("https://evil.com/phish"), "")
        self.assertEqual(sanitize_return_to("//evil.com/explorer"), "")
        self.assertEqual(sanitize_return_to("/\\evil.com"), "")
        self.assertEqual(sanitize_return_to("/not-allowlisted?x=1"), "")
        self.assertEqual(sanitize_return_to("javascript:alert(1)"), "")
        self.assertEqual(sanitize_return_to("/explorer?open=CN1&focus=CN1"), "/explorer?open=CN1&focus=CN1")

    def test_parse_open_paths_caps_depth_and_node_count(self) -> None:
        raw = ",".join([f"CN1/E{i:03d}" for i in range(30)] + ["CN1/E001/2026-12-01/EXTRA"])
        parsed = parse_open_paths(raw)
        self.assertEqual(len(parsed), 20)
        self.assertFalse(any(p.count("/") >= 3 for p in parsed))

    def test_csv_formula_neutralization_preserves_numbers(self) -> None:
        self.assertEqual(sanitize_csv_cell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(sanitize_csv_cell("  +1+1"), "'  +1+1")
        self.assertEqual(sanitize_csv_cell("-formula"), "'-formula")
        self.assertEqual(sanitize_csv_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(sanitize_csv_cell("\tbad"), "'\tbad")
        self.assertEqual(sanitize_csv_cell("\n=1"), "'\n=1")
        self.assertEqual(sanitize_csv_cell(-1.5), -1.5)
        self.assertEqual(sanitize_csv_cell(42), 42)
        self.assertEqual(sanitize_csv_cell(None), "")
        self.assertEqual(sanitize_csv_cell("Nguyễn Văn A"), "Nguyễn Văn A")


class PortalRouteAndSecurityTests(unittest.TestCase):
    def _build_client(self, settings: Settings) -> TestClient:
        app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        return TestClient(app)

    def test_founder_all_screens_headers_and_labels(self) -> None:
        fake_cockpit = {
            "branchCount": 4,
            "activeEmployeeCount": 3,
            "syntheticEmployeeCount": 3,
            "rawMitaPunchCount": 3846,
            "syntheticPunchCount": 2,
            "calculatedPayrollRows": 1,
            "flaggedRiskCount": 0,
            "openPeriodCount": 1,
            "latestHeartbeatDate": "2026-12-26T10:00:47+07:00",
            "latestHeartbeatStatus": "OK",
            "snapshotDate": "2026-12-26T10:35:00+07:00",
        }
        fake_rows = [
            {
                "attendanceDate": "2026-12-01",
                "employeeCode": "DEMO001",
                "displayName": "<script>alert(1)</script>",
                "branchCode": "CN1",
                "shiftCode": "DEMO_CA1",
                "totalWorkingMin": 480,
                "dayMin": 480,
                "nightMin": 0,
                "otMin": 0,
                "totalManDay": "1.00",
                "punchStatusFlag": "Paired Punches",
                "calculatedDate": "2026-12-01T17:00:00+07:00",
            }
        ]
        fake_pager = {
            "rows": fake_rows,
            "total": 1488,
            "page": 1,
            "page_size": 100,
            "total_pages": 15,
            "start_idx": 1,
            "end_idx": 100,
            "has_prev": False,
            "has_next": True,
            "sort": "date",
            "dir": "desc",
        }
        empty_pager = {
            "rows": [],
            "total": 0,
            "page": 1,
            "page_size": 100,
            "total_pages": 1,
            "start_idx": 0,
            "end_idx": 0,
            "has_prev": False,
            "has_next": False,
            "sort": "code",
            "dir": "asc",
        }
        fake_flags = [{"punchStatusFlag": "No Punch", "flagCount": 33}]
        settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", dev_user_role="FOUNDER")
        client = self._build_client(settings)

        with (
            patch("app.main.fetch_cockpit", return_value=fake_cockpit),
            patch("app.main.fetch_branch_summary", return_value=[]),
            patch("app.main.fetch_periods", return_value=[]),
            patch("app.main.fetch_heartbeats", return_value=[]),
            patch("app.main.fetch_daily_attendance_page", return_value=fake_pager),
            patch("app.main.fetch_employee_summary_page", return_value=empty_pager),
            patch("app.main.fetch_fraud_signals_page", return_value=empty_pager),
            patch("app.main.fetch_fraud_tier_counts", return_value=[]),
            patch("app.main.fetch_fraud_30d", return_value=[]),
            patch("app.main.fetch_risk_queue_page", return_value=empty_pager),
            patch("app.main.fetch_risk_tier_counts", return_value={"ATTENTION": 143, "ESCALATION": 0, "GOOD": 1346}),
            patch("app.main.fetch_risk_flag_counts", return_value=fake_flags),
            patch("app.main.fetch_adjustments", return_value=[]),
            patch("app.main.fetch_adjustment_history", return_value=[]),
            patch("app.main.fetch_directory_page", return_value=empty_pager),
            patch("app.main.fetch_tong_cong_matrix", return_value={"year": 2026, "month": 12, "days": list(range(1, 32)), "groups": [], "grandTotal": {"employees": 0, "totalHours": 0.0, "dayHours": 0.0, "nightHours": 0.0, "otHours": 0.0, "totalManDay": 0.0}, "rowCount": 0}),
            patch("app.main.fetch_employee_detail_rollup", return_value={"employees": [], "grandTotal": {"employees": 0, "shifts": 0, "totalHours": 0.0, "dayHours": 0.0, "nightHours": 0.0, "otHours": 0.0, "totalManDay": 0.0}}),
            patch("app.main.get_engine", return_value=object()),
        ):
            for path in ("/", "/summary", "/tong-cong", "/detail-by-employee", "/workhours", "/partials/workhours", "/rule-trace", "/risk", "/partials/risk", "/fraud", "/partials/fraud", "/adjustments", "/directory", "/rules"):
                resp = client.get(path)
                self.assertEqual(resp.status_code, 200, f"GET {path} failed")
                self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertIn("script-src 'self'", resp.headers.get("Content-Security-Policy", ""))

            # Verify XSS escaping, pagination totals, demo toggle, and honest labels
            wh = client.get("/workhours")
            self.assertNotIn("<script>alert(1)</script>", wh.text)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", wh.text)
            self.assertIn("Dữ liệu mẫu", wh.text)
            self.assertIn("1–100", wh.text)
            self.assertIn("1488", wh.text)
            self.assertIn("Hiện dữ liệu mẫu", wh.text)
            self.assertIn('hx-history="false"', wh.text)

            # /risk is retired and redirects to /duyet-cong/so-bo?tab=attention
            risk_redir = client.get("/risk", follow_redirects=False)
            self.assertEqual(risk_redir.status_code, 302)
            self.assertTrue(risk_redir.headers.get("location", "").startswith("/duyet-cong/so-bo?tab=attention"))

            adj = client.get("/adjustments")
            self.assertIn("Yêu cầu điều chỉnh chấm công (SCD2)", adj.text)
            self.assertIn("Chế độ chỉ đọc (an toàn)", adj.text)

            cockpit = client.get("/")
            self.assertIn("3846", cockpit.text)
            self.assertIn("không", cockpit.text)
            self.assertIn("No Punch (33)", cockpit.text)

    def test_employee_rbac_denies_privileged_pages_and_fragments(self) -> None:
        settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", dev_user_role="EMPLOYEE")
        client = self._build_client(settings)
        # Client attempts to spoof FOUNDER via headers — must be ignored!
        spoof = {"X-User-Email": "admin@pmk.vn", "X-Dev-Role": "FOUNDER"}
        for path in ("/", "/explorer", "/partials/explorer", "/summary", "/tong-cong", "/detail-by-employee", "/risk", "/partials/risk", "/fraud", "/partials/fraud", "/adjustments", "/directory", "/partials/employee-options", "/export/summary", "/export/risk", "/export/fraud", "/export/directory", "/export/tong-cong"):
            resp = client.get(path, headers=spoof)
            self.assertEqual(resp.status_code, 403, f"Expected 403 for EMPLOYEE on {path}")

        ops_settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", dev_user_role="OPS_PAYROLL")
        ops_client = self._build_client(ops_settings)
        for path in ("/fraud", "/partials/fraud", "/export/fraud"):
            resp = ops_client.get(path, headers=spoof)
            self.assertEqual(resp.status_code, 403, f"Expected 403 for OPS_PAYROLL on {path}")

        # EMPLOYEE without linked employee_code fails closed (403)
        for path in ("/workhours", "/partials/workhours", "/export/workhours", "/rule-trace", "/punches/PMK00184/2026-12-22"):
            self.assertEqual(client.get(path).status_code, 403, f"Expected fail-closed 403 for unlinked EMPLOYEE on {path}")

        # EMPLOYEE with employee_code=PMK00184 cannot read/export another employee (403)
        scoped = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", dev_user_role="EMPLOYEE", dev_employee_code="PMK00184")
        scoped_client = self._build_client(scoped)
        for path in ("/workhours?q=PMK00003", "/partials/workhours?q=PMK00003", "/export/workhours?q=PMK00003", "/rule-trace?q=PMK00003", "/punches/PMK00003/2026-12-22"):
            self.assertEqual(scoped_client.get(path).status_code, 403, f"Expected cross-employee 403 for {path}")

        # Overlong exact_employee_code must fail closed (ValueError), never silently truncate to 50 chars
        from app.db import fetch_daily_attendance_page
        with self.assertRaisesRegex(ValueError, "exceeds maximum length"):
            fetch_daily_attendance_page(object(), exact_employee_code="Z" * 51)  # type: ignore[arg-type]

    def test_unauthenticated_and_iap_fail_closed(self) -> None:
        dev_off = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", dev_auth_enabled_user=False)
        client = self._build_client(dev_off)
        for path in ("/", "/workhours", "/partials/workhours", "/risk", "/partials/risk", "/adjustments", "/directory"):
            self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.get("/healthz").status_code, 200)

        iap = Settings(auth_mode="iap", app_env="prod", iap_expected_audience="/projects/123/global/backendServices/456")
        iap_client = self._build_client(iap)
        self.assertEqual(iap_client.get("/workhours").status_code, 401)


class PortalLiveDatabaseRbacTests(unittest.TestCase):
    """Verifies effective least-privilege grants for hr_portal_ro on local PG 18."""

    def test_hr_portal_ro_reads_views_only_and_denied_all_base_tables(self) -> None:
        try:
            conn = psycopg2.connect(host="127.0.0.1", port=5436, dbname="pmk_hr_local", user="hr_portal_ro", connect_timeout=2)
        except psycopg2.OperationalError as exc:
            self.skipTest(f"Local PG 18 not reachable on 127.0.0.1:5436: {exc}")

        try:
            with conn.cursor() as cur:
                cur.execute("SHOW default_transaction_read_only;")
                self.assertEqual(cur.fetchone()[0], "on")

                for view_name in (
                    "vwFounderCockpit",
                    "vwPayrollPeriodStatus",
                    "vwAgentHeartbeat",
                    "vwDailyAttendance",
                    "vwRiskQueue",
                    "vwAdjustmentInbox",
                    "vwEmployeeDirectory",
                    "vwBranchSummary",
                    "vwEmployeeSummary",
                    "vwFraudSignals",
                    "vwFraud30d",
                ):
                    cur.execute(f'SELECT * FROM hr."{view_name}" LIMIT 1;')
                    cur.fetchall()

                # Verify exact cross-view parity (non-DEMO): vwEmployeeSummary MUST match vwDailyAttendance
                cur.execute(
                    'SELECT COUNT(*), SUM("totalWorkingMin"), SUM("totalManDay") '
                    'FROM hr."vwEmployeeSummary" WHERE "dataKind" = \'PAYROLL\';'
                )
                emp_cnt, sum_min, sum_cong = cur.fetchone()
                cur.execute(
                    'SELECT COUNT(DISTINCT "employeeCode"), SUM("totalWorkingMin"), SUM("totalManDay") '
                    'FROM hr."vwDailyAttendance" WHERE "employeeCode" NOT LIKE \'DEMO%\';'
                )
                d_emp_cnt, d_sum_min, d_sum_cong = cur.fetchone()
                self.assertEqual(emp_cnt, d_emp_cnt)
                if emp_cnt > 0:
                    self.assertIsNotNone(sum_min)
                    self.assertIsNotNone(sum_cong)
                    self.assertEqual(sum_min, d_sum_min)
                    self.assertEqual(sum_cong, d_sum_cong)

                # Every single core*/pii* table MUST be denied
                for table_name in (
                    "coreAgentHeartbeat",
                    "coreBranch",
                    "coreEmployee",
                    "coreEmployeeCert",
                    "coreHolidayCalendar",
                    "corePayrollFinal",
                    "corePayrollPeriod",
                    "corePortalUser",
                    "corePunch",
                    "coreSchedVersion",
                    "coreShiftAssignment",
                    "coreShiftTemplate",
                    "piiEmployee",
                ):
                    with self.assertRaises(psycopg2.errors.InsufficientPrivilege, msg=f"Should deny {table_name}"):
                        cur.execute(f'SELECT 1 FROM hr."{table_name}" LIMIT 1;')
                    conn.rollback()

                # Write MUST fail
                with self.assertRaises((psycopg2.errors.ReadOnlySqlTransaction, psycopg2.errors.InsufficientPrivilege)):
                    cur.execute("CREATE TEMP TABLE _t (x INT);")
                conn.rollback()
        finally:
            conn.close()

    def test_prelim_column_picker_allowlist(self) -> None:
        from app.db import DEFAULT_PRELIM_COL_KEYS, PRELIM_COLUMNS, parse_prelim_columns

        self.assertEqual(len(PRELIM_COLUMNS), 33)
        # Empty / invalid input falls back to defaults
        self.assertEqual(
            tuple(c["key"] for c in parse_prelim_columns("")),
            DEFAULT_PRELIM_COL_KEYS,
        )
        self.assertEqual(
            tuple(c["key"] for c in parse_prelim_columns("DROP TABLE x; --,invalidCol")),
            DEFAULT_PRELIM_COL_KEYS,
        )
        # Mixed CSV + repeated query params keep canonical sheet order and drop unknown keys
        picked = parse_prelim_columns(["lateInMin,badCol", "employeeCode", "deptName"])
        self.assertEqual([c["key"] for c in picked], ["employeeCode", "deptName", "lateInMin"])

    def test_resolve_saved_columns_persistence(self) -> None:
        from app.db import PRELIM_COLUMNS
        from app.main import _resolve_saved_columns

        valid = {c["key"] for c in PRELIM_COLUMNS}
        # 1. Explicit valid query param -> use it and persist cookie
        raw, persist = _resolve_saved_columns(["employeeCode,lateInMin"], "deptName", valid)
        self.assertEqual(raw, ["employeeCode,lateInMin"])
        self.assertTrue(persist)
        # 2. Returning to page without ?cols= -> restore saved cookie (never override with default)
        raw, persist = _resolve_saved_columns([], "employeeCode,lateInMin", valid)
        self.assertEqual(raw, ["employeeCode,lateInMin"])
        self.assertFalse(persist)
        # 3. Garbage/SQLi query param -> do not overwrite valid cookie
        raw, persist = _resolve_saved_columns(["DROP TABLE x; --"], "employeeCode,lateInMin", valid)
        self.assertEqual(raw, ["employeeCode,lateInMin"])
        self.assertFalse(persist)
        # 4. Neither query nor cookie -> empty (caller falls back to default)
        raw, persist = _resolve_saved_columns([], "", valid)
        self.assertEqual(raw, [])
        self.assertFalse(persist)

    def test_pin_hash_and_session_token_security(self) -> None:
        from app.auth import PortalUser, hash_pin, make_session_token, parse_session_token, verify_pin

        hashed = hash_pin("246810")
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertNotIn("246810", hashed)
        self.assertTrue(verify_pin("246810", hashed))
        self.assertFalse(verify_pin("000000", hashed))
        self.assertFalse(verify_pin("246810", "malformed$hash"))

        settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1", csrf_secret="unit-test-secret")
        emp = PortalUser(email="nv1@local.pmk", role_code="EMPLOYEE", auth_source="PIN", employee_code="PMK000001")
        tok = make_session_token(emp, settings)
        parsed = parse_session_token(tok, settings)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.employee_code, "PMK000001")
        self.assertEqual(parsed.role_code, "EMPLOYEE")
        # Tampered signature fails closed
        self.assertIsNone(parse_session_token(tok + "a", settings))
        # Expired token fails closed
        expired = make_session_token(emp, settings, ttl_seconds=-10)
        self.assertIsNone(parse_session_token(expired, settings))

    def test_login_page_renders_without_inline_style(self) -> None:
        settings = Settings(auth_mode="dev", app_env="local", bind_host="127.0.0.1")
        with patch.dict(os.environ, {}, clear=True):
            app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        client = TestClient(app)
        for mode in ("pin", "google"):
            r = client.get(f"/login?mode={mode}")
            self.assertEqual(r.status_code, 200)
            self.assertNotIn('style="', r.text)


if __name__ == "__main__":
    unittest.main()

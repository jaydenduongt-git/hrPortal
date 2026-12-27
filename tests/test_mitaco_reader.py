"""Unit tests for Week 2 1-way MITACOSQL -> PostgreSQL 18 punch reader."""

from __future__ import annotations

import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text

from ingest.mitaco.reader import (  # noqa: E402
    WatermarkStore,
    assert_readonly_mita_sql,
    attach_readonly_mita_guard,
    build_mita_select_sql,
    canonical_punch_hash,
    to_vn_datetime,
    transform_rows,
)
from ingest.mitaco.syncEmployeePayroll import (  # noqa: E402
    build_employee_select_sql,
    build_payroll_select_sql,
)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


class MitacoReaderTests(unittest.TestCase):
    def test_select_sql_is_strictly_read_only_and_non_pii(self) -> None:
        sql = build_mita_select_sql().upper()
        self.assertIn("FROM DBO.CHECKINOUT", sql)
        for forbidden in ("INSERT", "UPDATE", "DELETE", "DROP", "TRUNCATE", "NHANVIEN", "HINHANH", "CMND", "TIENLUONG"):
            self.assertNotIn(forbidden, sql)

    def test_canonical_hash_is_deterministic_and_sensitive_to_fields(self) -> None:
        dt = datetime.datetime(2026, 12, 20, 8, 55, 58, tzinfo=VN_TZ)
        h1 = canonical_punch_hash(1001, "9001", dt, "CN1_MAY1")
        h2 = canonical_punch_hash(1001, " 9001 ", dt, " CN1_MAY1 ")
        h3 = canonical_punch_hash(1002, "9001", dt, "CN1_MAY1")
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)
        self.assertEqual(len(h1), 64)

    def test_transform_rows_converts_naive_local_to_vn_tz(self) -> None:
        rows = [
            {
                "sourceRowId": 42,
                "deviceEmployeeCode": "123",
                "punchDateRaw": datetime.datetime(2026, 12, 20, 7, 30, 0),
                "deviceName": " CN2 ",
                "deviceNumber": 2,
                "punchType": "I",
            }
        ]
        out = transform_rows(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["punchDate"].utcoffset(), datetime.timedelta(hours=7))
        self.assertEqual(out[0]["deviceName"], "CN2")
        self.assertEqual(out[0]["punchSource"], "MITA")

    def test_watermark_store_persists_in_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = WatermarkStore(Path(td) / "wm.db")
            self.assertIsNone(store.get("mitaco-lan-reader"))
            ts = to_vn_datetime(datetime.datetime(2026, 12, 25, 17, 0, 0))
            store.set("mitaco-lan-reader", ts)
            self.assertEqual(store.get("mitaco-lan-reader"), ts)

    def test_readonly_mita_guard_blocks_all_writes_and_bypasses(self) -> None:
        # All legitimate SELECT queries in hrPortal MUST pass
        assert_readonly_mita_sql(build_mita_select_sql())
        assert_readonly_mita_sql(build_employee_select_sql())
        assert_readonly_mita_sql(build_payroll_select_sql())
        assert_readonly_mita_sql("WITH cte AS (SELECT 1 AS x) SELECT x FROM cte")

        # Adversarial write, DDL, exec, batch, and comment-obfuscated payloads MUST fail closed
        blocked_payloads = [
            "",
            "   ",
            "INSERT INTO dbo.CheckInOut VALUES (1)",
            "UPDATE dbo.CheckInOut SET MaChamCong = '1'",
            "DELETE FROM dbo.CheckInOut WHERE ID = 1",
            "MERGE dbo.CheckInOut AS t USING x AS s ON 1=1",
            "EXEC dbo.usp_RefreshAttendancePayroll",
            "EXECUTE sp_executesql N'SELECT 1'",
            "SELECT * INTO dbo.EvilCopy FROM dbo.CheckInOut",
            "SELECT 1; DROP TABLE dbo.CheckInOut",
            "-- harmless comment\nDELETE FROM dbo.CheckInOut",
            "/* block comment */ EXEC dbo.usp_Any",
            "TRUNCATE TABLE dbo.CheckInOut",
            "ALTER TABLE dbo.CheckInOut ADD x INT",
            "GRANT SELECT ON dbo.CheckInOut TO public",
            "SELECT * FROM dbo.CheckInOut WHERE 1=1 -- ;",
        ]
        for sql in blocked_payloads:
            with self.assertRaises(PermissionError, msg=f"Guard failed to block: {sql!r}"):
                assert_readonly_mita_sql(sql)

    def test_attach_readonly_guard_blocks_at_sqlalchemy_execution(self) -> None:
        eng = attach_readonly_mita_guard(create_engine("sqlite:///:memory:"))
        with eng.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT 1")).scalar_one(), 1)
            with self.assertRaises(PermissionError):
                conn.execute(text("CREATE TABLE hacked (id INT)"))
            with self.assertRaises(PermissionError):
                conn.execute(text("DELETE FROM nonexistent"))


if __name__ == "__main__":
    unittest.main()

"""Unit tests for read-only MITACOSQL -> PostgreSQL 18 syncDaemon helpers."""

from __future__ import annotations

import datetime
import unittest

from ingest.mitaco.reader import assert_readonly_mita_sql
from ingest.mitaco.syncDaemon import (
    build_probe_queries,
    default_payroll_window,
    diff_fingerprints,
)


class SyncDaemonUnitTests(unittest.TestCase):
    def test_all_probe_queries_pass_readonly_guard(self) -> None:
        queries = build_probe_queries()
        self.assertGreaterEqual(len(queries), 4)
        for tbl, sql in queries.items():
            assert_readonly_mita_sql(sql)
            self.assertNotIn(";", sql, f"Semicolon found in probe for {tbl}")

    def test_default_payroll_window(self) -> None:
        start, end = default_payroll_window(datetime.date(2026, 12, 27))
        self.assertEqual(start, datetime.date(2026, 12, 1))
        self.assertEqual(end, datetime.date(2026, 12, 29))

    def test_diff_fingerprints_detects_changes_and_skips_unchanged(self) -> None:
        prev = {
            "dbo.CheckInOut": {"maxId": 100, "rowCount": 50, "sourceChecksum": None},
            "dbo.CaLamViecNew": {"maxId": None, "rowCount": 61, "sourceChecksum": "12345"},
            "dbo.NHANVIEN": {"maxId": None, "rowCount": 83, "sourceChecksum": "99999"},
        }
        # Exact match -> nothing changed
        self.assertEqual(diff_fingerprints(prev, dict(prev)), [])

        # Late offline punch raises rowCount even if maxId stays 100
        late = {**prev, "dbo.CheckInOut": {"maxId": 100, "rowCount": 51, "sourceChecksum": None}}
        self.assertEqual(diff_fingerprints(prev, late), ["dbo.CheckInOut"])

        # New table added -> included
        with_new = {
            **prev,
            "dbo.tbl_AttendancePayrollFinal": {"maxId": None, "rowCount": 1488, "sourceChecksum": "777"},
        }
        self.assertEqual(diff_fingerprints(prev, with_new), ["dbo.tbl_AttendancePayrollFinal"])

        # Checksum change triggers sync
        cs = {**prev, "dbo.CaLamViecNew": {"maxId": None, "rowCount": 61, "sourceChecksum": "54321"}}
        self.assertEqual(diff_fingerprints(prev, cs), ["dbo.CaLamViecNew"])

        # force_all returns every table
        self.assertEqual(diff_fingerprints(prev, dict(prev), force_all=True), sorted(prev.keys()))


if __name__ == "__main__":
    unittest.main()

"""Unit tests for read-only MITACOSQL -> PostgreSQL 18 syncDaemon helpers."""

from __future__ import annotations

import datetime
import unittest

from ingest.mitaco.reader import assert_readonly_mita_sql, build_mita_select_since_id_sql
from ingest.mitaco.syncDaemon import (
    build_day_probe_queries,
    build_probe_queries,
    classify_day_status,
    default_payroll_window,
    default_reconcile_window,
    diff_fingerprints,
    filter_open_payroll_dates,
)


class SyncDaemonUnitTests(unittest.TestCase):
    def test_all_probe_queries_pass_readonly_guard(self) -> None:
        fp_queries = build_probe_queries()
        # Slice 2A: dbo.tbl_ShiftPunchRules retired from MITA sync (PG owns expectedPunches)
        self.assertNotIn("dbo.tbl_ShiftPunchRules", fp_queries)
        # Legacy payroll copy retired: HR Portal owns final attendance records
        self.assertNotIn("dbo.tbl_AttendancePayrollFinal", fp_queries)
        self.assertNotIn("dbo.tbl_AttendancePayrollFinal", build_day_probe_queries())
        self.assertIn("TenChamCong", fp_queries["dbo.NHANVIEN"])
        queries = [
            *[(f"fp:{k}", v) for k, v in fp_queries.items()],
            *[(f"day:{k}", v) for k, v in build_day_probe_queries().items()],
            ("sinceId", build_mita_select_since_id_sql()),
        ]
        self.assertEqual(len(queries), 6)
        for label, sql in queries:
            assert_readonly_mita_sql(sql)
            self.assertNotIn(";", sql, f"Semicolon found in probe for {label}")

    def test_filter_open_payroll_dates_skips_protected_months(self) -> None:
        protected = {datetime.date(2026, 11, 1)}
        dates = [datetime.date(2026, 11, 29), datetime.date(2026, 11, 30), datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)]
        open_d, prot_d = filter_open_payroll_dates(dates, protected)
        self.assertEqual(open_d, [datetime.date(2026, 12, 1), datetime.date(2026, 12, 2)])
        self.assertEqual(prot_d, [datetime.date(2026, 11, 29), datetime.date(2026, 11, 30)])

    def test_classify_day_status_all_cases(self) -> None:
        self.assertEqual(classify_day_status(0, 0, 0, 0), "NO_MITA_DATA")
        self.assertEqual(classify_day_status(10, 1000, 0, 0), "MISSING")
        self.assertEqual(classify_day_status(0, 0, 5, 500), "SOURCE_DELETED")
        self.assertEqual(classify_day_status(10, 1000, 8, 800), "PARTIAL")
        self.assertEqual(classify_day_status(8, 800, 10, 1000), "SOURCE_DELETED")
        self.assertEqual(classify_day_status(10, 1000, 10, 999), "CHANGED")
        self.assertEqual(classify_day_status(10, 1000, 10, 1000), "MATCHED")

    def test_default_reconcile_window_covers_45_days(self) -> None:
        start, end = default_reconcile_window(datetime.date(2026, 12, 27), days=45)
        self.assertEqual((end - start).days, 45)
        self.assertEqual(end, datetime.date(2026, 12, 28))

    def test_default_payroll_window(self) -> None:
        # Sun 2026-12-27 -> yesterday Sat 2026-12-26 -> [Mon 2026-12-21, Sun 2026-12-27)
        start, end = default_payroll_window(datetime.date(2026, 12, 27))
        self.assertEqual(start, datetime.date(2026, 12, 21))
        self.assertEqual(end, datetime.date(2026, 12, 27))
        # Mon 2026-12-28 -> yesterday Sun 2026-12-27 -> previous week [2026-12-21, 2026-12-28)
        self.assertEqual(
            default_payroll_window(datetime.date(2026, 12, 28)),
            (datetime.date(2026, 12, 21), datetime.date(2026, 12, 28)),
        )
        # Tue 2026-12-29 -> yesterday Mon 2026-12-28 -> current week Mon only [2026-12-28, 2026-12-29)
        self.assertEqual(
            default_payroll_window(datetime.date(2026, 12, 29)),
            (datetime.date(2026, 12, 28), datetime.date(2026, 12, 29)),
        )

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

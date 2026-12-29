"""Unit tests for yesterday-anchored weekly MITA sync window and lock filtering."""

from __future__ import annotations

import datetime
import unittest

from ingest.mitaco.syncDaemon import default_payroll_window, filter_open_payroll_dates


class SyncDaemonWindowTests(unittest.TestCase):
    def test_monday_pulls_previous_week_mon_to_sun(self) -> None:
        # Monday 2026-12-28 -> yesterday is Sun 2026-12-27 -> [Mon 2026-12-21, Mon 2026-12-28)
        start, end = default_payroll_window(datetime.date(2026, 12, 28))
        self.assertEqual(start, datetime.date(2026, 12, 21))
        self.assertEqual(end, datetime.date(2026, 12, 28))

    def test_tuesday_pulls_current_week_monday_only(self) -> None:
        # Tuesday 2026-12-29 -> yesterday is Mon 2026-12-28 -> [2026-12-28, 2026-12-29)
        start, end = default_payroll_window(datetime.date(2026, 12, 29))
        self.assertEqual(start, datetime.date(2026, 12, 28))
        self.assertEqual(end, datetime.date(2026, 12, 29))

    def test_sunday_pulls_current_week_mon_to_sat(self) -> None:
        # Sunday 2027-01-03 -> yesterday is Sat 2027-01-02 -> [2026-12-28, 2027-01-03)
        start, end = default_payroll_window(datetime.date(2027, 1, 3))
        self.assertEqual(start, datetime.date(2026, 12, 28))
        self.assertEqual(end, datetime.date(2027, 1, 3))

    def test_filter_skips_today_locked_days_and_locked_months_cross_month(self) -> None:
        today = datetime.date(2027, 1, 3)
        candidates = [
            datetime.date(2026, 12, 28),
            datetime.date(2026, 12, 29),
            datetime.date(2026, 12, 31),
            datetime.date(2027, 1, 1),
            datetime.date(2027, 1, 2),
            datetime.date(2027, 1, 3),  # today -> MUST skip
            datetime.date(2027, 1, 4),  # future -> MUST skip
        ]
        open_d, skipped_d = filter_open_payroll_dates(
            candidates,
            protected_months={datetime.date(2026, 12, 1)},  # Dec locked, Jan open
            locked_dates={datetime.date(2027, 1, 1)},       # Jan 1 day-locked
            today=today,
        )
        self.assertEqual(open_d, [datetime.date(2027, 1, 2)])
        self.assertEqual(
            skipped_d,
            [
                datetime.date(2026, 12, 28),
                datetime.date(2026, 12, 29),
                datetime.date(2026, 12, 31),
                datetime.date(2027, 1, 1),
                datetime.date(2027, 1, 3),
                datetime.date(2027, 1, 4),
            ],
        )


if __name__ == "__main__":
    unittest.main()


class ScheduleApprovalGateTests(unittest.TestCase):
    def test_gate_blocks_when_any_branch_or_group_missing_or_not_approved(self) -> None:
        from ingest.mitaco.syncDaemon import check_target_week_all_approved

        statuses = {
            (bc, sg): "APPROVED"
            for bc in ("CN1", "CN2", "CN3", "CN4")
            for sg in ("KHO_HANG", "BAN_HANG")
        }
        # 7/8 approved (missing BAN_HANG on CN3) MUST block
        statuses[("CN3", "BAN_HANG")] = "DRAFT"
        ok, pending = check_target_week_all_approved(statuses)
        self.assertFalse(ok)
        self.assertEqual(pending, ["Bán:CN3"])

        # Missing KHO_HANG on CN4 MUST block
        del statuses[("CN4", "KHO_HANG")]
        ok2, pending2 = check_target_week_all_approved(statuses)
        self.assertFalse(ok2)
        self.assertEqual(pending2, ["Bán:CN3", "Kho:CN4"])

    def test_gate_allows_only_when_all_eight_branch_group_pairs_approved(self) -> None:
        from ingest.mitaco.syncDaemon import check_target_week_all_approved

        statuses = {
            (bc, sg): "APPROVED"
            for bc in ("CN1", "CN2", "CN3", "CN4")
            for sg in ("KHO_HANG", "BAN_HANG")
        }
        ok, pending = check_target_week_all_approved(statuses)
        self.assertTrue(ok)
        self.assertEqual(pending, [])

"""Regression tests for Audit Fix D3 engine lifecycle and caching."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

from sqlalchemy import create_engine, text

from ingest.mitaco import reader, syncDaemon


class AuditD3EngineLifecycleTests(unittest.TestCase):
    def test_load_mita_engine_caches_singleton_guards_readonly_and_dedups_sys_path(self) -> None:
        fake_eng = create_engine("sqlite:///:memory:", future=True)
        root_str = str(reader.ATTENDANCE_ROOT)
        original_cache = reader._MITA_ENGINE
        original_path = list(sys.path)
        mock_load_env = mock.MagicMock()
        mock_create = mock.MagicMock(return_value=fake_eng)
        fake_common = mock.MagicMock(load_env=mock_load_env, create_mssql_engine=mock_create)
        try:
            reader._MITA_ENGINE = None
            sys.path[:] = [p for p in sys.path if p != root_str]
            with mock.patch.dict(sys.modules, {"src.common": fake_common}):
                eng1 = reader.load_mita_engine()
                eng2 = reader.load_mita_engine()

            self.assertIs(eng1, eng2)
            self.assertEqual(mock_create.call_count, 1)
            self.assertEqual(mock_load_env.call_count, 1)
            self.assertEqual(sys.path.count(root_str), 1)
            with eng1.connect() as conn:
                with self.assertRaises(PermissionError):
                    conn.execute(text("DELETE FROM CheckInOut"))
        finally:
            reader._MITA_ENGINE = original_cache
            sys.path[:] = original_path
            fake_eng.dispose()

    def test_run_sync_cycle_disposes_engine_on_locked_skip_and_error(self) -> None:
        for raise_err in (False, True):
            fake_eng = mock.MagicMock()
            fake_conn = mock.MagicMock()
            fake_eng.connect.return_value.__enter__.return_value = fake_conn
            if raise_err:
                fake_conn.execute.side_effect = RuntimeError("db boom")
            else:
                fake_conn.execute.return_value.scalar_one.return_value = False

            with mock.patch.object(syncDaemon, "create_engine", return_value=fake_eng):
                if raise_err:
                    with self.assertRaisesRegex(RuntimeError, "db boom"):
                        syncDaemon.run_sync_cycle(
                            pg_url="postgresql+psycopg2://example/db",
                            state_db=Path("/tmp/unused-state.db"),
                        )
                else:
                    res = syncDaemon.run_sync_cycle(
                        pg_url="postgresql+psycopg2://example/db",
                        state_db=Path("/tmp/unused-state.db"),
                    )
                    self.assertEqual(res["status"], "LOCKED_SKIP")

            fake_eng.dispose.assert_called_once()

    def test_reader_sync_punches_disposes_and_holds_watermark_on_error(self) -> None:
        import datetime

        from ingest.mitaco import syncEmployeePayroll, syncShiftTemplates

        raw_row = {
            "sourceRowId": 1,
            "deviceEmployeeCode": "900001",
            "punchDateRaw": datetime.datetime(2026, 12, 1, 8, 0, 0),
            "deviceName": "D1",
            "deviceNumber": 1,
            "punchType": "I",
        }

        for raise_err in (False, True):
            fake_mita = mock.MagicMock()
            fake_mita.connect.return_value.__enter__.return_value.execute.return_value.mappings.return_value = [raw_row]
            fake_pg = mock.MagicMock()
            fake_pg_conn = fake_pg.begin.return_value.__enter__.return_value
            if raise_err:
                fake_pg_conn.execute.side_effect = RuntimeError("pg fail")
            else:
                fake_pg_conn.execute.return_value.rowcount = 1
            fake_wm = mock.MagicMock()

            with (
                mock.patch.object(reader, "load_mita_engine", return_value=fake_mita),
                mock.patch.object(reader, "create_engine", return_value=fake_pg),
                mock.patch.object(reader, "WatermarkStore", return_value=fake_wm),
            ):
                if raise_err:
                    with self.assertRaisesRegex(RuntimeError, "pg fail"):
                        reader.sync_punches(
                            pg_url="postgresql+psycopg2://example/db",
                            start_dt=datetime.datetime(2026, 12, 1, tzinfo=reader.VN_TZ),
                            end_dt=datetime.datetime(2026, 12, 2, tzinfo=reader.VN_TZ),
                            state_db=Path("/tmp/unused.db"),
                            advance_watermark=True,
                        )
                    fake_wm.return_value.set.assert_not_called()
                    fake_wm.set.assert_not_called()
                else:
                    reader.sync_punches(
                        pg_url="postgresql+psycopg2://example/db",
                        start_dt=datetime.datetime(2026, 12, 1, tzinfo=reader.VN_TZ),
                        end_dt=datetime.datetime(2026, 12, 2, tzinfo=reader.VN_TZ),
                        state_db=Path("/tmp/unused.db"),
                        advance_watermark=True,
                    )
                    fake_wm.set.assert_called_once()
            fake_pg.dispose.assert_called_once()

        # sync_punches_since_id disposes on success and failure.
        for raise_err in (False, True):
            fake_mita = mock.MagicMock()
            fake_mita.connect.return_value.__enter__.return_value.execute.return_value.mappings.return_value = [raw_row]
            fake_pg = mock.MagicMock()
            fake_pg_conn = fake_pg.begin.return_value.__enter__.return_value
            if raise_err:
                fake_pg_conn.execute.side_effect = RuntimeError("pg boom")
            else:
                fake_pg_conn.execute.return_value.rowcount = 1
            with (
                mock.patch.object(reader, "load_mita_engine", return_value=fake_mita),
                mock.patch.object(reader, "create_engine", return_value=fake_pg),
            ):
                if raise_err:
                    with self.assertRaisesRegex(RuntimeError, "pg boom"):
                        reader.sync_punches_since_id(pg_url="postgresql+psycopg2://example/db", min_id=0)
                else:
                    reader.sync_punches_since_id(pg_url="postgresql+psycopg2://example/db", min_id=0)
            fake_pg.dispose.assert_called_once()

        # sync_employees_and_payroll & sync_shifts_to_pg dispose on exception.
        fake_mita_emp = mock.MagicMock()
        fake_mita_emp.connect.return_value.__enter__.return_value.execute.return_value.mappings.return_value.all.return_value = [
            {"employeeCode": "DEMO1", "displayName": "A", "deviceEmployeeCode": "9001", "branchCode": "CN1"}
        ]
        fake_pg_emp = mock.MagicMock()
        fake_pg_emp.begin.return_value.__enter__.return_value.execute.side_effect = RuntimeError("emp fail")
        with (
            mock.patch.object(syncEmployeePayroll, "load_mita_engine", return_value=fake_mita_emp),
            mock.patch.object(syncEmployeePayroll, "validate_source_data"),
            mock.patch.object(syncEmployeePayroll, "create_engine", return_value=fake_pg_emp),
        ):
            with self.assertRaisesRegex(RuntimeError, "emp fail"):
                syncEmployeePayroll.sync_employees_and_payroll(pg_url="postgresql+psycopg2://example/db", start_date=datetime.date(2026, 12, 1), end_date=datetime.date(2026, 12, 2))
        fake_pg_emp.dispose.assert_called_once()

        fake_pg_sh = mock.MagicMock()
        fake_pg_sh.begin.return_value.__enter__.return_value.execute.side_effect = RuntimeError("sh fail")
        with mock.patch.object(syncShiftTemplates, "create_engine", return_value=fake_pg_sh):
            with self.assertRaisesRegex(RuntimeError, "sh fail"):
                syncShiftTemplates.sync_shifts_to_pg("postgresql+psycopg2://example/db", [])
        fake_pg_sh.dispose.assert_called_once()


if __name__ == "__main__":
    unittest.main()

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


if __name__ == "__main__":
    unittest.main()

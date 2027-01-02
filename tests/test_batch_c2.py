"""Tests for Batch C2 (atomic REPLACE_SCRATCH import + real-time session isActive/role re-check)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError

from app import auth, db
from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]


class _FakeResult:
    def __init__(self, value: int = 1) -> None:
        self._value = value

    def scalar_one(self) -> int:
        return self._value

    def all(self) -> list[object]:
        return []


class _FakeNested:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def __enter__(self) -> _FakeNested:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class _FakeConn:
    def __init__(self, fail_on_add: bool = False, fail_on_batch: bool = False) -> None:
        self.executed: list[str] = []
        self.nested_count = 0
        self.fail_on_add = fail_on_add
        self.fail_on_batch = fail_on_batch

    def begin_nested(self) -> _FakeNested:
        self.nested_count += 1
        return _FakeNested()

    def execute(self, stmt: object, _params: dict[str, object] | None = None) -> _FakeResult:
        sql = str(stmt)
        self.executed.append(sql)
        if self.fail_on_add and "fnAddScheduleCell" in sql:
            orig = Exception("locked day")
            orig.pgcode = "55000"  # type: ignore[attr-defined]
            raise DBAPIError("locked", {}, orig)
        if self.fail_on_batch and "fnRecordExcelImportBatch" in sql:
            raise RuntimeError("boom during batch record")
        return _FakeResult(42 if "fnRecordExcelImportBatch" in sql else 1)


class _FakeWriteEngine:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn
        self.begin_calls = 0
        self.rolled_back = False

    def begin(self) -> _FakeWriteEngine:
        self.begin_calls += 1
        return self

    def __enter__(self) -> _FakeConn:
        return self.conn

    def __exit__(self, exc_type: object, *_args: object) -> bool:
        if exc_type is not None:
            self.rolled_back = True
        return False


class BatchC2Tests(unittest.TestCase):
    def test_atomic_upsert_diff_uses_single_transaction_and_savepoints(self) -> None:
        conn = _FakeConn(fail_on_add=True)
        write_eng = _FakeWriteEngine(conn)
        with (
            mock.patch.object(db, "fetch_existing_schedule_emp_keys", return_value=set()),
            mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7),
        ):
            res = db.commit_drive_excel_import_atomic(
                mock.MagicMock(),
                write_eng,  # type: ignore[arg-type]
                drive_file_id="fid1",
                drive_file_name="lich.xlsx",
                drive_md5="md5",
                import_style="UPSERT_DIFF",
                target_week=52,
                target_year=2026,
                matched=[
                    {
                        "branchCode": "CN1",
                        "shiftCode": "CN1_DP_CD",
                        "attendanceDate": "2026-12-28",
                        "employeeCode": "PMK00001",
                    }
                ],
                unresolved=[],
                actor_email="hr@pmk.local",
                actor_role="HR",
                normalize_shift_fn=lambda s: s.upper(),
            )
        self.assertEqual(write_eng.begin_calls, 1)
        self.assertFalse(write_eng.rolled_back)
        self.assertEqual(conn.nested_count, 1)
        self.assertEqual(res["skipped"], 1)
        self.assertEqual(res["batch_id"], 42)

    def test_atomic_replace_scratch_rolls_back_on_fatal_error(self) -> None:
        conn = _FakeConn(fail_on_batch=True)
        write_eng = _FakeWriteEngine(conn)
        with (
            mock.patch.object(db, "fetch_existing_schedule_emp_keys", return_value=set()),
            mock.patch.object(db, "fetch_schedule_version_id_for_date", return_value=7),
            self.assertRaisesRegex(RuntimeError, "boom"),
        ):
            db.commit_drive_excel_import_atomic(
                mock.MagicMock(),
                write_eng,  # type: ignore[arg-type]
                drive_file_id="fid1",
                drive_file_name="lich.xlsx",
                drive_md5="md5",
                import_style="REPLACE_SCRATCH",
                target_week=52,
                target_year=2026,
                matched=[],
                unresolved=[
                    {
                        "branchCode": "CN1",
                        "shiftCode": "CN1_DP_CD",
                        "attendanceDate": "2026-12-28",
                        "sourceFile": "lich.xlsx",
                        "sourceTab": "CN1",
                        "rawName": "A TEST",
                        "lookupKey": "a test",
                    }
                ],
                actor_email="hr@pmk.local",
                actor_role="HR",
                normalize_shift_fn=lambda s: s.upper(),
            )
        self.assertEqual(write_eng.begin_calls, 1)
        self.assertTrue(write_eng.rolled_back)

    def test_session_refresh_rejects_disabled_deleted_and_syncs_role(self) -> None:
        settings = Settings(auth_mode="dev", session_secret="s")
        user = auth.PortalUser(email="u@pmk.local", role_code="HR", auth_source="PIN", employee_code="OLD01")
        with (
            mock.patch.object(db, "get_engine", autospec=True, return_value=mock.MagicMock()),
            mock.patch.object(
                db,
                "fetch_portal_user_status",
                return_value={"email": "u@pmk.local", "roleCode": "HR", "employeeCode": "", "isActive": False},
            ),
            self.assertRaises(HTTPException) as ctx,
        ):
            auth._refresh_session_user_from_db(user, settings)
        self.assertEqual(ctx.exception.status_code, 401)

        # Deleted user (row is None) must fail closed 401
        with (
            mock.patch.object(db, "get_engine", autospec=True, return_value=mock.MagicMock()),
            mock.patch.object(db, "fetch_portal_user_status", return_value=None),
            self.assertRaises(HTTPException) as ctx_del,
        ):
            auth._refresh_session_user_from_db(user, settings)
        self.assertEqual(ctx_del.exception.status_code, 401)

        # Syncs updated role and clears stale employeeCode when DB clears it
        with (
            mock.patch.object(db, "get_engine", autospec=True, return_value=mock.MagicMock()),
            mock.patch.object(
                db,
                "fetch_portal_user_status",
                return_value={"email": "u@pmk.local", "roleCode": "AUDITOR", "employeeCode": "", "isActive": True},
            ),
        ):
            refreshed = auth._refresh_session_user_from_db(user, settings)
        self.assertEqual(refreshed.role_code, "AUDITOR")
        self.assertEqual(refreshed.employee_code, "")

        # IAP mode fails closed 503 on DB error
        iap_settings = Settings(auth_mode="iap", app_env="prod", iap_expected_audience="aud", csrf_secret="c", session_secret="s")
        with (
            mock.patch.object(db, "get_engine", autospec=True, side_effect=RuntimeError("db down")),
            self.assertRaises(HTTPException) as ctx_iap,
        ):
            auth._refresh_session_user_from_db(user, iap_settings)
        self.assertEqual(ctx_iap.exception.status_code, 503)

        # DEV_LOCAL bypasses DB lookup
        dev_user = auth.PortalUser(email="d@pmk.local", role_code="FOUNDER", auth_source="DEV_LOCAL")
        self.assertEqual(auth._refresh_session_user_from_db(dev_user, settings), dev_user)


if __name__ == "__main__":
    unittest.main()

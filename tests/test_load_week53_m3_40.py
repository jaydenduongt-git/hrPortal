"""Regression tests for M3-40 fail-closed staging in ingest/schedule/loadWeek53.py."""

from __future__ import annotations

import datetime
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from ingest.schedule import loadWeek53 as lw


class LoadWeek53M340Tests(unittest.TestCase):
    def _mock_engine_and_wb(
        self,
        *,
        resolve_result: dict[str, object] | None = None,
        templates: list[tuple[int, str, datetime.time, int]] | None = None,
    ) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
        eng = MagicMock()
        main_conn = MagicMock()
        queue_conn = MagicMock()
        cm_main = MagicMock()
        cm_main.__enter__.return_value = main_conn
        cm_queue = MagicMock()
        cm_queue.__enter__.return_value = queue_conn
        eng.begin.side_effect = [cm_main, cm_queue]

        branches_res = MagicMock()
        branches_res.mappings.return_value.all.return_value = [{"branchId": 1, "branchCode": "CN1"}]
        tpl_res = MagicMock()
        tpl_rows = templates if templates is not None else [(10, "CN1_KH_Ca1", datetime.time(8, 0), 480)]
        tpl_res.mappings.return_value.all.return_value = [
            {"templateId": tid, "shiftCode": sc, "startLocal": st, "durationMin": dur}
            for tid, sc, st, dur in tpl_rows
        ]
        # Advisory lock query precedes FOR UPDATE version lookup.
        lock_res = MagicMock()
        ver_res = MagicMock()
        ver_res.mappings.return_value.first.return_value = {"versionId": 5, "status": "DRAFT"}

        side_effects = [branches_res, tpl_res, lock_res, ver_res]
        if resolve_result is not None:
            r_emp = MagicMock()
            r_emp.mappings.return_value.one.return_value = resolve_result
            side_effects.append(r_emp)
            if resolve_result.get("matchStatus") != "MATCHED":
                r_key = MagicMock()
                r_key.scalar_one.return_value = "a unknown"
                side_effects.append(r_key)
        main_conn.execute.side_effect = side_effects

        q_exists = MagicMock()
        q_exists.fetchone.return_value = None
        queue_conn.execute.side_effect = [q_exists, MagicMock()]

        wb = MagicMock()
        wb.sheetnames = [next(iter(lw.TAB_TO_BRANCH))]
        wb.__getitem__.return_value = MagicMock()
        return eng, wb, main_conn, queue_conn

    def _run_with_mocks(
        self,
        *,
        parsed_rows: list[SimpleNamespace],
        resolve_result: dict[str, object] | None = None,
        templates: list[tuple[int, str, datetime.time, int]] | None = None,
    ) -> tuple[MagicMock, MagicMock, Exception | None]:
        eng, wb, main_conn, queue_conn = self._mock_engine_and_wb(
            resolve_result=resolve_result,
            templates=templates,
        )
        exc: Exception | None = None
        with (
            patch.object(lw, "create_engine", return_value=eng),
            patch.object(lw, "seed_aliases_from_sheet", return_value={"aliases": 0}),
            patch.object(lw.openpyxl, "load_workbook", return_value=wb),
            patch.object(lw, "parse_branch_tab", return_value=(parsed_rows, {})),
        ):
            try:
                lw.load_week53("postgresql+psycopg2://mock", Path("a.xlsx"), Path("w.xlsx"))
            except SystemExit as e:
                exc = e
        return main_conn, queue_conn, exc

    def test_empty_parsed_rows_fails_closed_before_delete(self) -> None:
        main_conn, _qconn, exc = self._run_with_mocks(parsed_rows=[])
        self.assertIsNotNone(exc)
        self.assertIn("parsed 0 rows", str(exc))
        executed_sql = "\n".join(str(c.args[0]) for c in main_conn.execute.call_args_list)
        self.assertNotIn("DELETE FROM", executed_sql)

    def test_unresolved_alias_queues_separately_redacts_pii_and_skips_delete(self) -> None:
        row = SimpleNamespace(work_date="2026-12-28", employee_raw="Nguyễn Secret Name", shift_code="CN1_KH_Ca1")
        main_conn, queue_conn, exc = self._run_with_mocks(
            parsed_rows=[row],
            resolve_result={"employeeId": None, "matchStatus": "UNKNOWN"},
        )
        self.assertIsNotNone(exc)
        msg = str(exc)
        self.assertIn("unresolvedCount=1", msg)
        self.assertNotIn("Nguyễn Secret Name", msg)
        executed_sql = "\n".join(str(c.args[0]) for c in main_conn.execute.call_args_list)
        self.assertNotIn("DELETE FROM", executed_sql)
        q_sql = "\n".join(str(c.args[0]) for c in queue_conn.execute.call_args_list)
        self.assertIn('INSERT INTO hr."coreAliasReviewQueue"', q_sql)

    def test_missing_template_fails_closed_before_delete(self) -> None:
        row = SimpleNamespace(work_date="2026-12-28", employee_raw="A Test", shift_code="CN1_KH_UNKNOWN")
        main_conn, _qconn, exc = self._run_with_mocks(
            parsed_rows=[row],
            resolve_result={"employeeId": 99, "matchStatus": "MATCHED"},
            templates=[],
        )
        self.assertIsNotNone(exc)
        self.assertIn("CN1_KH_UNKNOWN", str(exc))
        executed_sql = "\n".join(str(c.args[0]) for c in main_conn.execute.call_args_list)
        self.assertNotIn("DELETE FROM", executed_sql)

    def test_duplicate_assignment_in_sheet_fails_closed_before_delete(self) -> None:
        r1 = SimpleNamespace(work_date="2026-12-28", employee_raw="A One", shift_code="CN1_KH_Ca1")
        r2 = SimpleNamespace(work_date="2026-12-28", employee_raw="A One Alt", shift_code="CN1_KH_Ca1")
        eng = MagicMock()
        main_conn = MagicMock()
        cm = MagicMock()
        cm.__enter__.return_value = main_conn
        eng.begin.return_value = cm
        branches_res = MagicMock()
        branches_res.mappings.return_value.all.return_value = [{"branchId": 1, "branchCode": "CN1"}]
        tpl_res = MagicMock()
        tpl_res.mappings.return_value.all.return_value = [
            {"templateId": 10, "shiftCode": "CN1_KH_Ca1", "startLocal": datetime.time(8, 0), "durationMin": 480}
        ]
        ver_res = MagicMock()
        ver_res.mappings.return_value.first.return_value = {"versionId": 5, "status": "DRAFT"}
        emp1 = MagicMock()
        emp1.mappings.return_value.one.return_value = {"employeeId": 42, "matchStatus": "MATCHED"}
        emp2 = MagicMock()
        emp2.mappings.return_value.one.return_value = {"employeeId": 42, "matchStatus": "MATCHED"}
        main_conn.execute.side_effect = [branches_res, tpl_res, MagicMock(), ver_res, emp1, emp2]
        wb = MagicMock()
        wb.sheetnames = [next(iter(lw.TAB_TO_BRANCH))]
        wb.__getitem__.return_value = MagicMock()
        exc: Exception | None = None
        with (
            patch.object(lw, "create_engine", return_value=eng),
            patch.object(lw, "seed_aliases_from_sheet", return_value={"aliases": 0}),
            patch.object(lw.openpyxl, "load_workbook", return_value=wb),
            patch.object(lw, "parse_branch_tab", return_value=([r1, r2], {})),
        ):
            try:
                lw.load_week53("postgresql+psycopg2://mock", Path("a.xlsx"), Path("w.xlsx"))
            except SystemExit as e:
                exc = e
        self.assertIsNotNone(exc)
        self.assertIn("duplicateAssignments=1", str(exc))
        executed_sql = "\n".join(str(c.args[0]) for c in main_conn.execute.call_args_list)
        self.assertNotIn("DELETE FROM", executed_sql)

    def test_duplicate_branch_tabs_fail_closed_before_second_delete(self) -> None:
        tab_name = next(iter(lw.TAB_TO_BRANCH))
        eng = MagicMock()
        main_conn = MagicMock()
        cm = MagicMock()
        cm.__enter__.return_value = main_conn
        eng.begin.return_value = cm
        branches_res = MagicMock()
        branches_res.mappings.return_value.all.return_value = [{"branchId": 1, "branchCode": lw.TAB_TO_BRANCH[tab_name]}]
        tpl_res = MagicMock()
        tpl_res.mappings.return_value.all.return_value = []
        main_conn.execute.side_effect = [branches_res, tpl_res]
        wb = MagicMock()
        wb.sheetnames = [tab_name, f"{tab_name} "]
        exc: Exception | None = None
        with (
            patch.object(lw, "create_engine", return_value=eng),
            patch.object(lw, "seed_aliases_from_sheet", return_value={"aliases": 0}),
            patch.object(lw.openpyxl, "load_workbook", return_value=wb),
        ):
            try:
                lw.load_week53("postgresql+psycopg2://mock", Path("a.xlsx"), Path("w.xlsx"))
            except SystemExit as e:
                exc = e
        self.assertIsNotNone(exc)
        self.assertIn("duplicate branch tab", str(exc))

    def test_clean_branch_runs_delete_then_insert_with_matching_lock_key(self) -> None:
        row = SimpleNamespace(work_date="2026-12-28", employee_raw="A Good", shift_code="CN1_KH_Ca1")
        eng = MagicMock()
        main_conn = MagicMock()
        cm = MagicMock()
        cm.__enter__.return_value = main_conn
        eng.begin.return_value = cm
        branches_res = MagicMock()
        branches_res.mappings.return_value.all.return_value = [{"branchId": 1, "branchCode": "CN1"}]
        tpl_res = MagicMock()
        tpl_res.mappings.return_value.all.return_value = [
            {"templateId": 10, "shiftCode": "CN1_KH_Ca1", "startLocal": datetime.time(8, 0), "durationMin": 480}
        ]
        ver_res = MagicMock()
        ver_res.mappings.return_value.first.return_value = {"versionId": 5, "status": "DRAFT"}
        emp_res = MagicMock()
        emp_res.mappings.return_value.one.return_value = {"employeeId": 42, "matchStatus": "MATCHED"}
        audit_res = MagicMock()
        audit_res.scalar_one.return_value = 0
        main_conn.execute.side_effect = [branches_res, tpl_res, MagicMock(), ver_res, emp_res, audit_res, MagicMock(), MagicMock()]
        wb = MagicMock()
        wb.sheetnames = [next(iter(lw.TAB_TO_BRANCH))]
        wb.__getitem__.return_value = MagicMock()
        with (
            patch.object(lw, "create_engine", return_value=eng),
            patch.object(lw, "seed_aliases_from_sheet", return_value={"aliases": 0}),
            patch.object(lw.openpyxl, "load_workbook", return_value=wb),
            patch.object(lw, "parse_branch_tab", return_value=([row], {})),
        ):
            res = lw.load_week53("postgresql+psycopg2://mock", Path("a.xlsx"), Path("w.xlsx"))
        self.assertEqual(res["insertedAssignments"], 1)
        lock_params = main_conn.execute.call_args_list[2].args[1]
        self.assertEqual(lock_params["lk"], "hr_ensure_sched_ver|1|2026-12-28")
        sql_list = [str(c.args[0]) for c in main_conn.execute.call_args_list]
        del_idx = next(i for i, s in enumerate(sql_list) if "DELETE FROM" in s)
        ins_idx = next(i for i, s in enumerate(sql_list) if 'INSERT INTO hr."coreShiftAssignment"' in s)
        self.assertLess(del_idx, ins_idx)

    def test_parser_returning_none_fails_closed_before_delete(self) -> None:
        eng, wb, main_conn, _qconn = self._mock_engine_and_wb()
        exc: Exception | None = None
        with (
            patch.object(lw, "create_engine", return_value=eng),
            patch.object(lw, "seed_aliases_from_sheet", return_value={"aliases": 0}),
            patch.object(lw.openpyxl, "load_workbook", return_value=wb),
            patch.object(lw, "parse_branch_tab", return_value=None),
        ):
            try:
                lw.load_week53("postgresql+psycopg2://mock", Path("a.xlsx"), Path("w.xlsx"))
            except SystemExit as e:
                exc = e
        self.assertIsNotNone(exc)
        self.assertIn("returned empty/None", str(exc))
        executed_sql = "\n".join(str(c.args[0]) for c in main_conn.execute.call_args_list)
        self.assertNotIn("DELETE FROM", executed_sql)


if __name__ == "__main__":
    unittest.main()

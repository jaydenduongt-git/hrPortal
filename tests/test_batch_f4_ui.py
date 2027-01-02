"""Regression tests for B4-1/B4-2 UI & JS fixes (M3-160, M3-168, M3-170, M3-171, M3-172)."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class BatchF4UiFixesTests(unittest.TestCase):
    def test_m3_168_171_172_lich_dnd_guards_and_shift_normalization(self) -> None:
        js = (ROOT / "app/static/lich-dnd.js").read_text(encoding="utf-8")
        self.assertIn("if (window.__pmkLichDndBound) return;", js)
        self.assertIn("window.__pmkLichDndBound = true;", js)
        self.assertNotIn("executeMove(", js)
        self.assertIn("performMove({", js)
        self.assertIn('normalize("NFC")', js)
        self.assertIn('.replace(/Đ/g, "D")', js)

    def test_m3_160_170_modal_decide_contract_and_abort_controller(self) -> None:
        js = (ROOT / "app/static/prelim-bulk.js").read_text(encoding="utf-8")
        html = (ROOT / "app/templates/partials/prelim_edit_modal.html").read_text(encoding="utf-8")
        self.assertIn("new AbortController()", js)
        self.assertIn("modalReqSeq", js)
        self.assertIn('err.name === "AbortError"', js)
        self.assertIn('".pr-mp-decide-btn"', js)
        self.assertIn('dParams.set("adjustment_key"', js)
        self.assertIn('dParams.set("expected_revision"', js)
        self.assertIn('data-decision="APPROVED"', html)
        self.assertNotIn('value="APPROVE"', html)

    def test_base_html_bumps_cache_bust_versions(self) -> None:
        base_html = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
        self.assertIn("lich-dnd.js?v=33", base_html)
        self.assertIn("prelim-bulk.js?v=26", base_html)


if __name__ == "__main__":
    unittest.main()

"""Adversarial unit tests for scripts/review_receipt.py (3-model pre-commit gate)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import review_receipt as rr  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")
    }
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    return repo


def _write_receipt(
    repo: Path,
    state: dict[str, str],
    *,
    author: str = "gemini",
    schema_version: object = 1,
    claude_rc: object = 0,
    claude_verdict: str = "PASS",
    codex_rc: object = 0,
    codex_verdict: str = "PASS",
    diff_sha256: str | None = None,
    parent: str | None = None,
) -> Path:
    rdir = rr.get_receipt_dir(repo)
    rdir.mkdir(parents=True, exist_ok=True)
    receipt_parent = state["parent"] if parent is None else parent
    path = rr.get_receipt_path(rdir, receipt_parent, state["tree"])
    payload = {
        "schemaVersion": schema_version,
        "tree": state["tree"],
        "parent": receipt_parent,
        "diffSha256": state["diffSha256"] if diff_sha256 is None else diff_sha256,
        "createdDate": "2027-01-01T00:00:00+00:00",
        "authorModel": author,
        "reviewers": {
            "claude": {"rc": claude_rc, "verdict": claude_verdict},
            "codex": {"rc": codex_rc, "verdict": codex_verdict},
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class ReviewReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        # Strip all GIT_* env vars (e.g. exported by git hooks) so tests never touch the real repo
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        patcher = mock.patch.dict(os.environ, clean_env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_parse_verdict_strict_final_and_single(self) -> None:
        self.assertEqual(rr.parse_verdict("looks good\nVERDICT: PASS\n"), "PASS")
        self.assertEqual(rr.parse_verdict("**VERDICT:** FAIL\n\n"), "FAIL")
        self.assertIsNone(rr.parse_verdict("no verdict line here"))
        self.assertIsNone(rr.parse_verdict("VERDICT: PASS\nVERDICT: FAIL\n"))
        self.assertIsNone(rr.parse_verdict("VERDICT: PASS\nVERDICT: PASS\n"))
        self.assertIsNone(rr.parse_verdict("VERDICT: PASS\ntrailing note\n"))
        self.assertIsNone(rr.parse_verdict("VERDICT: FAIL (blocking)\nVERDICT: PASS\n"))
        self.assertIsNone(rr.parse_verdict("**VERDICT**: FAIL\nVERDICT: PASS\n"))
        self.assertIsNone(rr.parse_verdict("verdict: pass"))

    def test_build_review_prompt_blocks_oversized_diff(self) -> None:
        snap = {
            "tree": "a" * 40,
            "parent": "b" * 40,
            "diffBase": "b" * 40,
            "stat": "big file",
            "diffBytes": b"x" * (rr.MAX_INLINE_DIFF_BYTES + 1),
            "diffSha256": "c" * 64,
        }
        with self.assertRaises(rr.GateError):
            rr._build_review_prompt(snap)

    def test_redact_url_creds_removes_embedded_token(self) -> None:
        self.assertEqual(
            rr._redact_url_creds("https://user:secret@github.com/org/repo.git"),
            "https://***@github.com/org/repo.git",
        )

    def test_verify_blocks_invalid_utf8_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("utf8 test\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            rdir = rr.get_receipt_dir(repo)
            rdir.mkdir(parents=True, exist_ok=True)
            rr.get_receipt_path(rdir, state["parent"], state["tree"]).write_bytes(b"\xff\xfe\x00")
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
            # Duplicate JSON keys (e.g. FAIL followed by PASS) must fail closed
            dup_json = (
                '{"schemaVersion":1,"tree":"' + state["tree"] + '","parent":"'
                + state["parent"] + '","diffSha256":"' + state["diffSha256"]
                + '","authorModel":"gemini","reviewers":{'
                '"claude":{"rc":0,"verdict":"FAIL","verdict":"PASS"},'
                '"codex":{"rc":0,"verdict":"PASS"}}}'
            )
            rr.get_receipt_path(rdir, state["parent"], state["tree"]).write_text(
                dup_json, encoding="utf-8"
            )
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)

    def test_commit_msg_leaves_empty_message_untouched_and_blocks_empty_waiver(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("empty msg test\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            msg = Path(tmpdir) / "COMMIT_MSG"
            msg.write_text("# comment only\n   \n", encoding="utf-8")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-commit-msg", str(msg)]), 0
            )
            self.assertEqual(msg.read_text(encoding="utf-8"), "# comment only\n   \n")
            msg.write_text("feat: test\n\nReview-Waiver:\n", encoding="utf-8")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-commit-msg", str(msg)]), 2
            )

    def test_verify_passes_with_valid_dual_pass_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("hello world\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state)
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 0)

    def test_verify_blocks_boolean_schema_and_rc(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("bool test\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state, schema_version=True)
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
            _write_receipt(repo, state, claude_rc=False)
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)

    def test_verify_blocks_missing_malformed_and_bad_author(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("change\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state, author="claude")
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
            rdir = rr.get_receipt_dir(repo)
            rr.get_receipt_path(rdir, state["parent"], state["tree"]).write_text(
                "{bad json", encoding="utf-8"
            )
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)

    def test_verify_blocks_stale_tree_parent_and_diff_sha(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("v1\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state, parent="a" * 40)
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
            _write_receipt(repo, state, diff_sha256="b" * 64)
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
            _write_receipt(repo, state)
            (repo / "README.md").write_text("v2\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)

    def test_verify_range_happy_path_and_missing_receipt_with_matching_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            base = _git(repo, "rev-parse", "HEAD")
            (repo / "README.md").write_text("valid change\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            receipt_path = _write_receipt(repo, state)
            _git(
                repo,
                "commit",
                "-m",
                f"feat: valid\n\nReview-Receipt: {state['tree']}:{state['diffSha256']}\n",
            )
            head = _git(repo, "rev-parse", "HEAD")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-range", "--base", base, "--head", head]),
                0,
            )
            # Deleting receipt must fail even when trailer tree + diffSha256 match
            receipt_path.unlink()
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-range", "--base", base, "--head", head]),
                2,
            )

    def test_verify_range_ignores_trailer_text_in_commit_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            base = _git(repo, "rev-parse", "HEAD")
            (repo / "README.md").write_text("body spoof\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state)
            _git(
                repo,
                "commit",
                "--no-verify",
                "-m",
                f"feat: spoof\n\nReview-Receipt: {state['tree']}:{state['diffSha256']}\n\nNot a trailer block.\n",
            )
            head = _git(repo, "rev-parse", "HEAD")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-range", "--base", base, "--head", head]),
                2,
            )

    def test_commit_msg_handles_existing_trailers_and_scissors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("v1\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state)
            msg = Path(tmpdir) / "COMMIT_MSG"
            msg.write_text(
                "feat: test\n\nCo-Authored-By: Bot <bot@example.com>\n"
                "# ------------------------ >8 ------------------------\n"
                "# verbose diff\n",
                encoding="utf-8",
            )
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-commit-msg", str(msg)]), 0
            )
            content = msg.read_text(encoding="utf-8")
            above_scissors = content.split("# ------------------------ >8 ------------------------", 1)[0]
            trailer = f"Review-Receipt: {state['tree']}:{state['diffSha256']}"
            self.assertIn(trailer, above_scissors)
            self.assertIn("Co-Authored-By: Bot <bot@example.com>\nReview-Receipt:", above_scissors)
            # Lowercase forged trailer must fail closed (Git --if-exists doNothing is case-insensitive)
            msg.write_text("feat: bad\n\nreview-receipt: wrong\n", encoding="utf-8")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-commit-msg", str(msg)]), 2
            )

    def test_mnemonic_prefix_does_not_break_diff_sha_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            _git(repo, "config", "diff.mnemonicPrefix", "true")
            base = _git(repo, "rev-parse", "HEAD")
            (repo / "README.md").write_text("mnemonic test\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            _write_receipt(repo, state)
            _git(
                repo,
                "commit",
                "--no-verify",
                "-m",
                f"feat: mnemonic\n\nReview-Receipt: {state['tree']}:{state['diffSha256']}\n",
            )
            head = _git(repo, "rev-parse", "HEAD")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-range", "--base", base, "--head", head]),
                0,
            )

    def test_waiver_end_to_end_and_negative_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            base = _git(repo, "rev-parse", "HEAD")
            (repo / "README.md").write_text("urgent\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            state = rr.get_staged_state(repo)
            waiver_file = rr.get_waiver_file(repo)
            # Missing waiver file fails closed
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify", "--waiver", "DEC-999"]), 2
            )
            # Unpinned waiver fails closed
            waiver_file.parent.mkdir(parents=True, exist_ok=True)
            waiver_file.write_text(
                json.dumps({"waivers": [{"id": "DEC-UNPINNED"}]}),
                encoding="utf-8",
            )
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify", "--waiver", "DEC-UNPINNED"]), 2
            )
            # Missing parent in waiver must fail closed
            waiver_file.write_text(
                json.dumps({"waivers": [{"id": "DEC-NO-PARENT", "tree": state["tree"]}]}),
                encoding="utf-8",
            )
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify", "--waiver", "DEC-NO-PARENT"]), 2
            )
            # Pinned waiver passes verify -> verify-commit-msg -> verify-range
            waiver_file.write_text(
                json.dumps(
                    {
                        "waivers": [
                            {
                                "id": "DEC-999",
                                "parent": state["parent"],
                                "tree": state["tree"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify", "--waiver", "DEC-999"]), 0
            )
            msg = Path(tmpdir) / "WAIVER_MSG"
            msg.write_text("fix: emergency\n", encoding="utf-8")
            self.assertEqual(
                rr.main(
                    ["--cwd", str(repo), "verify-commit-msg", "--waiver", "DEC-999", str(msg)]
                ),
                0,
            )
            self.assertIn("Review-Waiver: DEC-999", msg.read_text(encoding="utf-8"))
            _git(repo, "commit", "--no-verify", "-F", str(msg))
            head = _git(repo, "rev-parse", "HEAD")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-range", "--base", base, "--head", head]),
                0,
            )

    def test_root_commit_diff_sha_helper_uses_empty_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            root_sha = _git(repo, "rev-parse", "HEAD")
            parent_id, digest = rr._commit_parent_and_diff_sha256(repo, root_sha)
            self.assertEqual(parent_id, "EMPTY")
            self.assertEqual(len(digest), 64)

    def test_cmd_run_mocked_unavailable_and_index_race(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "README.md").write_text("run test\n", encoding="utf-8")
            _git(repo, "add", "README.md")

            with (
                mock.patch.object(
                    rr, "_run_claude", return_value={"rc": 1, "verdict": "UNAVAILABLE", "output": "down"}
                ),
                mock.patch.object(
                    rr, "_run_codex", return_value={"rc": 124, "verdict": "TIMEOUT", "output": "timeout"}
                ),
            ):
                self.assertEqual(rr.main(["--cwd", str(repo), "run"]), 2)

            # Simulate index changing mid-review: must fail closed and refuse saving receipt
            def _mutate_index(*_args: object, **_kwargs: object) -> dict[str, object]:
                (repo / "README.md").write_text("mutated mid review\n", encoding="utf-8")
                _git(repo, "add", "README.md")
                return {"rc": 0, "verdict": "PASS", "output": "VERDICT: PASS"}

            with (
                mock.patch.object(rr, "_run_claude", side_effect=_mutate_index),
                mock.patch.object(
                    rr, "_run_codex", return_value={"rc": 0, "verdict": "PASS", "output": "VERDICT: PASS"}
                ),
            ):
                self.assertEqual(rr.main(["--cwd", str(repo), "run"]), 2)

    def test_verify_range_from_stdin_rejects_malformed_and_url_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            with mock.patch("sys.stdin", io.StringIO("bad line\n")):
                self.assertEqual(
                    rr.main(["--cwd", str(repo), "verify-range", "--from-stdin"]), 2
                )
            head = _git(repo, "rev-parse", "HEAD")
            with mock.patch(
                "sys.stdin", io.StringIO(f"refs/heads/main {head} refs/heads/main {'0' * 40}\n")
            ):
                self.assertEqual(
                    rr.main(
                        [
                            "--cwd",
                            str(repo),
                            "verify-range",
                            "--from-stdin",
                            "--remote",
                            "https://example.com/repo.git",
                        ]
                    ),
                    2,
                )

    def test_commit_diff_sha_helper_matches_raw_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            base = _git(repo, "rev-parse", "HEAD")
            (repo / "README.md").write_text("abc\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "--no-verify", "-m", "c1")
            head = _git(repo, "rev-parse", "HEAD")
            parent_id, digest = rr._commit_parent_and_diff_sha256(repo, head)
            expected_bytes = rr._git_canonical_diff_bytes(repo, [base, head])
            self.assertEqual(parent_id, base)
            self.assertEqual(digest, hashlib.sha256(expected_bytes).hexdigest())

    def test_select_codex_effort_auto_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = _init_repo(Path(tmpdir))
            (repo / "docs").mkdir()
            (repo / "docs" / "notes.md").write_text("doc\n", encoding="utf-8")
            _git(repo, "add", "docs/notes.md")
            self.assertEqual(rr._select_codex_effort(repo), "medium")
            self.assertEqual(rr._select_codex_effort(repo, override="medium"), "medium")
            self.assertEqual(rr._select_codex_effort(repo, override="high"), "high")
            self.assertEqual(rr._select_codex_effort(repo, override="xhigh"), "xhigh")

            # Docs-only run -> verify round trip records and accepts 'medium' effort.
            with (
                mock.patch.object(
                    rr, "_run_claude", return_value={"rc": 0, "verdict": "PASS", "output": "VERDICT: PASS"}
                ),
                mock.patch.object(
                    rr, "_run_codex", return_value={"rc": 0, "verdict": "PASS", "output": "VERDICT: PASS"}
                ) as mock_doc_codex,
            ):
                self.assertEqual(rr.main(["--cwd", str(repo), "run"]), 0)
            self.assertEqual(mock_doc_codex.call_args.args[3], "medium")
            doc_state = rr.get_staged_state(repo)
            doc_receipt = json.loads(
                rr.get_receipt_path(rr.get_receipt_dir(repo), doc_state["parent"], doc_state["tree"]).read_text()
            )
            self.assertEqual(doc_receipt["reviewers"]["codex"]["effort"], "medium")
            self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 0)

            (repo / "db" / "migrations").mkdir(parents=True)
            (repo / "db" / "migrations" / "099_test.sql").write_text("SELECT 1;\n", encoding="utf-8")
            _git(repo, "add", "db/migrations/099_test.sql")
            self.assertEqual(rr._select_codex_effort(repo), "high")
            self.assertEqual(rr._select_codex_effort(repo, override="xhigh"), "xhigh")
            with self.assertRaises(rr.GateError):
                rr._select_codex_effort(repo, override="medium")

            # Unicode SQL filename must not be defeated by git quoting.
            (repo / "sql").mkdir()
            (repo / "sql" / "lương.sql").write_text("SELECT 1;\n", encoding="utf-8")
            _git(repo, "reset")
            _git(repo, "add", "sql/lương.sql")
            self.assertEqual(rr._select_codex_effort(repo), "high")

            # Renaming a sensitive file (e.g. .githooks/pre-commit -> docs/notes.md) must stay high.
            _git(repo, "reset")
            (repo / ".githooks").mkdir()
            hook = repo / ".githooks" / "pre-commit"
            hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            _git(repo, "add", ".githooks/pre-commit")
            _git(repo, "commit", "--no-verify", "-m", "add hook")
            _git(repo, "mv", ".githooks/pre-commit", "docs/renamed_hook.md")
            self.assertEqual(rr._select_codex_effort(repo), "high")

            # Must remain high even when invoked from a subdirectory with diff.relative=true.
            _git(repo, "config", "diff.relative", "true")
            self.assertEqual(rr._select_codex_effort(repo / "docs"), "high")

            # Verify effort flag reaches codex CLI command and receipt JSON records it.
            captured_cmds: list[list[str]] = []

            def _fake_subproc(cmd: list[str], **_kwargs: object) -> mock.MagicMock:
                captured_cmds.append(cmd)
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_text("VERDICT: PASS\n", encoding="utf-8")
                m = mock.MagicMock()
                m.returncode = 0
                m.stderr = ""
                return m

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("CODEX_MODEL", None)
                with mock.patch.object(rr.subprocess, "run", side_effect=_fake_subproc):
                    res_high = rr._run_codex("prompt", repo, 30, effort="high")
                    res_xhigh = rr._run_codex("prompt", repo, 30, effort="xhigh")
            self.assertEqual(res_high["verdict"], "PASS")
            self.assertEqual(res_xhigh["verdict"], "PASS")
            self.assertIn("--ignore-user-config", captured_cmds[0])
            self.assertIn("--ephemeral", captured_cmds[0])
            self.assertEqual(captured_cmds[0][captured_cmds[0].index("-m") + 1], "gpt-6.3-astra")
            self.assertIn("model_reasoning_effort=high", captured_cmds[0])
            self.assertIn("model_reasoning_effort=xhigh", captured_cmds[1])
            self.assertEqual(rr._parse_tokens_used("done\ntokens used\n12,345\n"), 12345)
            self.assertEqual(rr._parse_tokens_used("tokens used\n7\r\ntokens used\r\n12345\r\n"), 12345)
            self.assertIsNone(rr._parse_tokens_used("tokens used\n12.5k\n"))
            self.assertIsNone(rr._parse_tokens_used("no count here"))
            prompt = rr._build_review_prompt(
                {"tree": "a" * 40, "parent": "b" * 40, "diffSha256": "c" * 64, "stat": "", "diffBytes": b"+x\n"}
            )
            self.assertIn("read the relevant SKILL.md", prompt)
            self.assertIn("trusted baseline skills only", prompt)
            self.assertNotIn("do not open unrelated SKILL.md", prompt)
            with mock.patch.dict(os.environ, {"CODEX_MODEL": "custom-model"}):
                with mock.patch.object(rr.subprocess, "run", side_effect=_fake_subproc):
                    rr._run_codex("prompt", repo, 30, effort="high")
            self.assertEqual(captured_cmds[-1][captured_cmds[-1].index("-m") + 1], "custom-model")
            with mock.patch.dict(os.environ, {"CODEX_MODEL": "   "}):
                with mock.patch.object(rr.subprocess, "run", side_effect=_fake_subproc):
                    rr._run_codex("prompt", repo, 30, effort="high")
            self.assertEqual(captured_cmds[-1][captured_cmds[-1].index("-m") + 1], "gpt-6.3-astra")

            with (
                mock.patch.object(
                    rr, "_run_claude", return_value={"rc": 0, "verdict": "PASS", "output": "VERDICT: PASS"}
                ),
                mock.patch.object(
                    rr, "_run_codex", return_value={"rc": 0, "verdict": "PASS", "output": "VERDICT: PASS"}
                ) as mock_codex,
            ):
                self.assertEqual(rr.main(["--cwd", str(repo), "run"]), 0)
            self.assertEqual(mock_codex.call_args.args[3], "high")
            state = rr.get_staged_state(repo)
            saved = json.loads(rr.get_receipt_path(rr.get_receipt_dir(repo), state["parent"], state["tree"]).read_text())
            self.assertEqual(saved["reviewers"]["codex"]["effort"], "high")

            # Gate script called by .githooks/pre-push must stay high.
            _git(repo, "reset")
            (repo / "scripts").mkdir()
            (repo / "scripts" / "portal_pre_push_check.py").write_text("# gate\n", encoding="utf-8")
            _git(repo, "add", "scripts/portal_pre_push_check.py")
            self.assertEqual(rr._select_codex_effort(repo), "high")

            # Core app security/RBAC files must also stay high and block downgrade to medium.
            _git(repo, "reset")
            (repo / "app").mkdir()
            (repo / "app" / "main.py").write_text("# app\n", encoding="utf-8")
            _git(repo, "add", "app/main.py")
            snap = rr.capture_staged_snapshot(repo)
            self.assertEqual(
                rr._select_codex_effort(repo, diff_base=snap["diffBase"], tree=snap["tree"]),
                "high",
            )
            with self.assertRaises(rr.GateError):
                rr._select_codex_effort(repo, override="medium", diff_base=snap["diffBase"], tree=snap["tree"])

            # Auth subdirectories and login templates must require high.
            _git(repo, "reset")
            (repo / "app" / "templates").mkdir(parents=True)
            (repo / "app" / "templates" / "login.html").write_text("<form></form>\n", encoding="utf-8")
            _git(repo, "add", "app/templates/login.html")
            self.assertEqual(rr._select_codex_effort(repo), "high")

            # Verification must reject a receipt downgraded to 'medium' when 'high' is required.
            snap_login = rr.capture_staged_snapshot(repo)
            rdir = rr.get_receipt_dir(repo)
            rdir.mkdir(parents=True, exist_ok=True)
            rpath = rr.get_receipt_path(rdir, snap_login["parent"], snap_login["tree"])
            for bad_codex_entry in (
                {"rc": 0, "verdict": "PASS", "effort": "medium"},
                {"rc": 0, "verdict": "PASS"},
                {"rc": 0, "verdict": "PASS", "effort": None},
            ):
                rpath.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "tree": snap_login["tree"],
                            "parent": snap_login["parent"],
                            "diffSha256": snap_login["diffSha256"],
                            "authorModel": "gemini",
                            "reviewers": {
                                "claude": {"rc": 0, "verdict": "PASS"},
                                "codex": bad_codex_entry,
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(rr.GateError):
                    rr._load_and_verify_receipt(
                        rdir,
                        tree=snap_login["tree"],
                        diff_sha256=snap_login["diffSha256"],
                        parent=snap_login["parent"],
                        cwd=repo,
                    )
            # CLI entry points must reject 'medium' or missing effort on a high diff.
            msg = Path(tmpdir) / "DOWNGRADE_MSG"
            msg.write_text(
                f"fix: downgrade test\n\nReview-Receipt: {snap_login['tree']}:{snap_login['diffSha256']}\n",
                encoding="utf-8",
            )
            base_sha = _git(repo, "rev-parse", "HEAD")
            for bad_entry in (
                {"rc": 0, "verdict": "PASS", "effort": "medium"},
                {"rc": 0, "verdict": "PASS"},
            ):
                rpath.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "tree": snap_login["tree"],
                            "parent": snap_login["parent"],
                            "diffSha256": snap_login["diffSha256"],
                            "authorModel": "gemini",
                            "reviewers": {
                                "claude": {"rc": 0, "verdict": "PASS"},
                                "codex": bad_entry,
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 2)
                self.assertEqual(rr.main(["--cwd", str(repo), "verify-commit-msg", str(msg)]), 2)

            # Valid 'high' and 'xhigh' receipts pass verify & verify-commit-msg; downgraded 'medium' fails verify-range.
            for ok_effort in ("high", "xhigh"):
                rpath.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "tree": snap_login["tree"],
                            "parent": snap_login["parent"],
                            "diffSha256": snap_login["diffSha256"],
                            "authorModel": "gemini",
                            "reviewers": {
                                "claude": {"rc": 0, "verdict": "PASS"},
                                "codex": {"rc": 0, "verdict": "PASS", "effort": ok_effort},
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(rr.main(["--cwd", str(repo), "verify"]), 0)
                self.assertEqual(rr.main(["--cwd", str(repo), "verify-commit-msg", str(msg)]), 0)
            rpath.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "tree": snap_login["tree"],
                        "parent": snap_login["parent"],
                        "diffSha256": snap_login["diffSha256"],
                        "authorModel": "gemini",
                        "reviewers": {
                            "claude": {"rc": 0, "verdict": "PASS"},
                            "codex": {"rc": 0, "verdict": "PASS", "effort": "medium"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            _git(repo, "commit", "--no-verify", "-F", str(msg))
            head_sha = _git(repo, "rev-parse", "HEAD")
            self.assertEqual(
                rr.main(["--cwd", str(repo), "verify-range", "--base", base_sha, "--head", head_sha]),
                2,
            )

            # Sensitive paths, nested non-test_*.py under tests/, trailing newline,
            # Unicode case-folding lookalike, and symlinks named docs/*.md must require high.
            self.assertIsNone(rr._MEDIUM_ALLOWLIST_RE.fullmatch("README.md\n"))
            self.assertIsNone(rr._MEDIUM_ALLOWLIST_RE.fullmatch("te\u017fts/test_file.py"))
            for rel_path in (
                ".github/CODEOWNERS",
                ".agents/skills/demo/SKILL.md",
                "app/csrf.py",
                "tests/test_group/conftest.py",
                "tests/test_migration_083.py",
                "tests/test_pg_integration.py",
                "tests/test_portal_app.py",
                "tests/test_batch_e1.py",
                "tests/test_RBAC.py",
            ):
                target = repo / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("x\n", encoding="utf-8")
                _git(repo, "add", rel_path)
                self.assertEqual(rr._select_codex_effort(repo), "high")
                _git(repo, "reset", "HEAD", rel_path)

            link_path = repo / "docs" / "vendor.md"
            link_path.symlink_to("/etc/passwd")
            _git(repo, "add", "docs/vendor.md")
            self.assertEqual(rr._select_codex_effort(repo), "high")
            _git(repo, "reset", "HEAD", "docs/vendor.md")
            link_path.unlink()


if __name__ == "__main__":
    unittest.main()

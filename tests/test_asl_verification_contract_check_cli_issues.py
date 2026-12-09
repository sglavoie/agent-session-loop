"""`asl contract-check` factual-issue, row-shape and session-selection tests.

Split from tests/test_asl_verification_contract_check_cli.py."""

from __future__ import annotations

import tempfile
from pathlib import Path

from tests.asl_verification_contract_check_cli_support import (
    ContractCheckCliBase,
)
from tests.support import (
    _contract_block,
    write_plan,
)


class ContractCheckCliIssueTests(ContractCheckCliBase):
    """`asl contract-check` static per-check contract diagnosis."""

    def test_file_missing_is_factual_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            contract = _contract_block(
                '{"type": "file_exists", "path": "absent.txt", "name": "f"}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            self.assertFalse(payload["ok"])
            self.assertEqual("contract-issues", payload["reason"])
            row = payload["checks"][0]
            self.assertEqual("factual-issue", row["status"])
            self.assertEqual("file-missing", row["reason"])
            self.assertEqual("1", row["session"])

    def test_regex_not_matched_is_factual_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            (repo_root / "target.txt").write_text("nothing here\n", encoding="utf-8")
            contract = _contract_block(
                '{"type": "regex_in_file", "path": "target.txt", '
                '"pattern": "WANTED", "name": "r"}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("regex-not-matched", row["reason"])

    def test_non_utf8_regex_target_is_factual_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            (repo_root / "target.txt").write_bytes(b"WANTED \xff\xfe\n")
            contract = _contract_block(
                '{"type": "regex_in_file", "path": "target.txt", '
                '"pattern": "WANTED", "name": "r"}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("factual-issue", row["status"])
            self.assertIn("cannot read target.txt", row["detail"])

    def test_command_not_runnable_is_factual_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            contract = _contract_block(
                '{"type": "command", "name": "c", '
                '"argv": ["asl-contract-check-missing-xyz"]}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("command-not-runnable", row["reason"])

    def test_missing_command_cwd_is_factual_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            contract = _contract_block(
                '{"type": "command", "name": "c", "argv": ["true"], '
                '"cwd": "no-such-dir"}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("command-not-runnable", row["reason"])
            self.assertIn("command cwd does not exist", row["detail"])

    def test_missing_cwd_root_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            contract = _contract_block('{"type": "file_exists", "path": "a"}')
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})
            missing = tmp_dir / "missing-root"

            code, payload = self._run(plan_dir, missing)

            self.assertEqual(1, code)
            self.assertEqual("cwd-error", payload["reason"])
            self.assertEqual(f"cwd does not exist: {missing}", payload["error"])

    def test_runnable_command_detail_is_shell_quoted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            contract = _contract_block(
                '{"type": "command", "name": "c", '
                '"argv": ["python3", "-c", "print(1); print(2)"]}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(0, code, payload)
            self.assertEqual(
                "command is runnable: python3 -c 'print(1); print(2)'",
                payload["checks"][0]["detail"],
            )

    def test_unversioned_python_is_factual_issue(self) -> None:
        # An unversioned ``python`` interpreter is frequently unavailable where
        # ``python3`` exists, so it stays actionable with the ``bare-python``
        # reason and a "use `python3`" detail (matching session-expand).
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            contract = _contract_block(
                '{"type": "command", "name": "c", '
                '"argv": ["python", "-c", "raise SystemExit(0)"]}'
            )
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("factual-issue", row["status"])
            self.assertEqual("bare-python", row["reason"])
            self.assertIn("use `python3`", row["detail"])

    def test_versioned_python3_inline_check_is_ok(self) -> None:
        # ``python3 -c`` and ``python3 <script>`` are valid inline evidence
        # checks and must not be rejected solely for lacking ``-m``.
        for argv in (
            '["python3", "-c", "raise SystemExit(0)"]',
            '["python3", "check_evidence.py"]',
            '["python3.11", "-c", "raise SystemExit(0)"]',
        ):
            with (
                self.subTest(argv=argv),
                tempfile.TemporaryDirectory() as tmp,
            ):
                tmp_dir = Path(tmp)
                plan_dir = tmp_dir / "plan"
                repo_root = tmp_dir / "repo"
                repo_root.mkdir()
                contract = _contract_block(
                    f'{{"type": "command", "name": "c", "argv": {argv}}}'
                )
                write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

                code, payload = self._run(plan_dir, repo_root)

                row = payload["checks"][0]
                self.assertNotEqual("bare-python", row["reason"])

    def test_missing_contract_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(plan_dir, ("pending",))

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("missing-contract", row["status"])
            self.assertIsNone(row["name"])

    def test_schema_error_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            # A command check with no argv fails the contract parser.
            contract = _contract_block('{"type": "command", "name": "c"}')
            write_plan(plan_dir, ("pending",), contracts_by_id={"1": contract})

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            row = payload["checks"][0]
            self.assertEqual("schema-error", row["status"])

    def test_contract_check_rows_have_uniform_shape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            valid = _contract_block(
                '{"type": "command", "name": "ok", "argv": ["true"]}',
                session="1",
            )
            malformed = _contract_block(
                '{"type": "command", "name": "bad"}', session="3"
            )
            write_plan(
                plan_dir,
                ("pending", "pending", "pending"),
                contracts_by_id={"1": valid, "3": malformed},
            )

            code, payload = self._run(plan_dir, repo_root)

            self.assertEqual(1, code)
            rows_by_status = {row["status"]: row for row in payload["checks"]}
            self.assertEqual(
                {"ok", "missing-contract", "schema-error"}, set(rows_by_status)
            )
            shapes = {frozenset(row) for row in payload["checks"]}
            self.assertEqual(1, len(shapes), [sorted(shape) for shape in shapes])

    def test_session_flag_narrows_to_single_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            (repo_root / "ok.txt").write_text("x\n", encoding="utf-8")
            good = _contract_block(
                '{"type": "file_exists", "path": "ok.txt", "name": "f"}'
            )
            bad = _contract_block(
                '{"type": "file_exists", "path": "absent.txt", "name": "f"}',
                session="2",
            )
            write_plan(
                plan_dir,
                ("pending", "pending"),
                contracts_by_id={"1": good, "2": bad},
            )

            # Session 1 alone is clean even though session 2 has an issue.
            code, payload = self._run(plan_dir, repo_root, "--session", "1")
            self.assertEqual(0, code)
            self.assertEqual({"1"}, {row["session"] for row in payload["checks"]})
            self.assertEqual("1", payload["session"])

    def test_unknown_session_is_invalid_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            plan_dir = tmp_dir / "plan"
            repo_root = tmp_dir / "repo"
            repo_root.mkdir()
            write_plan(plan_dir, ("pending",))

            code, payload = self._run(plan_dir, repo_root, "--session", "9")
            self.assertEqual(1, code)
            self.assertEqual("invalid-session", payload["reason"])

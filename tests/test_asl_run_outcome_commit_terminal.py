"""Commit-outcome, terminal-emission and portability tests for run_outcome."""

from __future__ import annotations

from tests.asl_run_outcome_support import (
    _PlanFixture,
    _RaisingStream,
    io,
    mock,
    redirect_stderr,
    redirect_stdout,
    run_outcome,
    subprocess,
    unittest,
)

ASL_TEST_PORTABLE = True


class CommitOutcomeTests(unittest.TestCase):
    """The commit lines, and the shapes the printer refuses to trust."""

    def test_the_scope_label_names_the_session_the_end_or_the_repository(
        self,
    ) -> None:
        for commit, expected in (
            ({"scope": "session", "session_id": "7"}, "session 7"),
            ({"scope": "session", "session": "7"}, "session 7"),
            ({"scope": "end"}, "end"),
            ({"scope": "session"}, "session"),
            ({}, "unknown"),
            (
                {"scope": "end", "repository_alias": "api"},
                "end, repository api",
            ),
            ({"scope": "end", "repo": "api"}, "end, repository api"),
        ):
            with self.subTest(commit=commit):
                self.assertEqual(expected, run_outcome._commit_scope_label(commit))

    def test_a_malformed_commits_block_prints_nothing_rather_than_raising(
        self,
    ) -> None:
        for commits in (None, "not-a-list", [None, 7, "row"]):
            with self.subTest(commits=commits):
                out = io.StringIO()
                with redirect_stdout(out):
                    run_outcome._print_commit_outcome_lines({"commits": commits})
                self.assertEqual("", out.getvalue())
                self.assertIsNone(run_outcome._last_commit({"commits": commits}))

    def test_the_success_and_failure_lines_name_the_sha_and_the_status(self) -> None:
        payload = {
            "commits": [
                {
                    "scope": "session",
                    "session_id": "1",
                    "commit_index": 1,
                    "success": True,
                    "commit_sha": "abc123",
                },
                {
                    "scope": "end",
                    "commit_index": 2,
                    "success": False,
                    "status_result": "dirty",
                },
            ]
        }
        out = io.StringIO()
        with redirect_stdout(out):
            run_outcome._print_commit_outcome_lines(payload)
        lines = out.getvalue().splitlines()
        self.assertEqual("Created commit abc123 (session 1)", lines[0])
        self.assertEqual("Commit 2 failed (end): dirty", lines[1])
        self.assertEqual(payload["commits"][-1], run_outcome._last_commit(payload))

    def test_the_model_and_effort_lines_omit_what_the_payload_omits(self) -> None:
        for block, expected in (
            ({}, []),
            ({"model": "opus"}, []),
            ({"model": "opus", "model_source": "flag"}, ["Model: opus (flag)"]),
            ({"effort": "high"}, ["Effort: high"]),
            (
                {"effort": "high", "effort_source": "config"},
                ["Effort: high (config)"],
            ),
        ):
            with self.subTest(block=block):
                out = io.StringIO()
                with redirect_stdout(out):
                    run_outcome._print_model_effort_lines(block)
                self.assertEqual(expected, out.getvalue().splitlines())


class TerminalEmissionTests(unittest.TestCase):
    """The last write of a run never becomes the reason the run failed."""

    def setUp(self) -> None:
        self.plan = _PlanFixture(self, ("pending",))

    def test_json_and_text_are_the_only_two_routes(self) -> None:
        payload = self.plan.error()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_outcome._emit_run_payload(self.plan.args("--json"), payload)
        self.assertIn('"reason": "invalid-input"', out.getvalue())

        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_outcome._emit_run_payload(self.plan.args(), payload)
        self.assertNotIn('"reason"', out.getvalue())
        self.assertIn("Plan: ", out.getvalue())

    def test_a_dead_pipe_is_swallowed_on_both_routes(self) -> None:
        # A recovered run whose original reader exited must not crash on its
        # final emission; the terminal copy is never the run's only record.
        payload = self.plan.error()
        for error in (BrokenPipeError("gone"), OSError("closed")):
            for tokens in ((), ("--json",)):
                with (
                    self.subTest(error=type(error).__name__, tokens=tokens),
                    redirect_stdout(_RaisingStream(error)),
                    redirect_stderr(io.StringIO()),
                ):
                    run_outcome._emit_run_payload(self.plan.args(*tokens), payload)

    def test_an_unrelated_error_still_propagates(self) -> None:
        # The swallow is scoped to a dead sink, not to "printing may fail".
        payload = self.plan.error()
        with (
            self.assertRaises(ValueError),
            redirect_stdout(_RaisingStream(ValueError("nope"))),
            redirect_stderr(io.StringIO()),
        ):
            run_outcome._emit_run_payload(self.plan.args(), payload)


class PortabilityTests(unittest.TestCase):
    """Nothing at this boundary shells out, which is the PORTABLE_MODULES claim."""

    def test_printing_every_outcome_spawns_no_process(self) -> None:
        plan = _PlanFixture(self, ("pending", "pending"))

        def refuse(*args: object, **kwargs: object) -> None:
            raise AssertionError("this boundary must not spawn a process")

        with (
            mock.patch.object(subprocess, "Popen", refuse),
            mock.patch.object(subprocess, "run", refuse),
            mock.patch.object(subprocess, "call", refuse),
            mock.patch.object(subprocess, "check_call", refuse),
            mock.patch.object(subprocess, "check_output", refuse),
        ):
            payload = plan.error(snapshot=plan.snapshot())
            self.assertTrue(payload)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                run_outcome._emit_run_payload(plan.args(), payload)
                run_outcome._emit_run_payload(plan.args("--json"), payload)


if __name__ == "__main__":
    unittest.main()

"""Shared constants and base classes for the reply flow test modules.

The end-to-end case lives in reply_flow_support_e2e and the timeout constants
in reply_flow_constants; both are re-exported here."""

from __future__ import annotations

import argparse
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from agent_session_loop import (
    events,
    mailbox,
    mailbox_constants,
    mailbox_leases,
    mailbox_models,
    mailbox_snapshot,
    mailbox_vocabulary,
    qna,
    run_coordination_mailbox_wait,
    run_coordination_wait_models,
    run_persistence,
    runner,
    state,
)
from tests.reply_flow_constants import (  # noqa: F401
    HELPER_THREAD_JOIN_TIMEOUT_SECONDS,
    LOOP_RUN_TIMEOUT_SECONDS,
    QUESTION_PUBLISH_TIMEOUT_SECONDS,
)
from tests.support import (
    REPO_ROOT,
    init_git_repo,
    write_plan,
)


class ReplyResumeFlowCase(unittest.TestCase):
    """Shared helpers for the reply/resume flow unit tests."""

    def _seed_paused_plan(
        self,
        tmp_dir: Path,
        *,
        last_message_text: str = "Should we use 1a or 1b?\n",
        statuses: tuple[str, ...] = ("pending", "pending"),
        paused_session_id: str = "1",
    ) -> tuple[Path, Path, Path]:
        init_git_repo(tmp_dir)
        plan_dir = tmp_dir / "plan"
        state_dir = tmp_dir / "state"
        write_plan(plan_dir, statuses)
        plan_state = state.plan_state_dir(plan_dir, state_dir)
        plan_state.mkdir(parents=True)
        state_path = plan_state / events.STATE_FILE_NAME
        last_message_path = tmp_dir / "last-message.txt"
        last_message_path.write_text(last_message_text, encoding="utf-8")
        turn = {
            "run_id": "run-prev",
            "turn_index": 2,
            "session_id": paused_session_id,
            "session": int(paused_session_id),
            "session_number": int(paused_session_id),
            "harness": "codex",
            "model": "gpt-5",
            "model_source": "flag",
            "effort": "high",
            "effort_source": "flag",
            "artifact_dir": str(plan_state / "runs" / "run-prev" / "turn-0002"),
            "stdout_path": str(plan_state / "stdout.log"),
            "stderr_path": str(plan_state / "stderr.log"),
            "last_message_path": str(last_message_path),
            "result_path": str(plan_state / "result.json"),
        }
        payload = {
            "ok": False,
            "paused": True,
            "reason": "runner-pause",
            "pause_reason": "runner-pause",
            "pause_message": "agent asked a question",
            "pause_details": {"session": int(paused_session_id)},
            "details": {"session": int(paused_session_id)},
            "run_id": "run-prev",
            "run_dir": str(plan_state / "runs" / "run-prev"),
            "harness": "codex",
            "model": "gpt-5",
            "effort": "high",
            "turns": [turn],
        }
        state_path.write_text(json.dumps(payload), encoding="utf-8")
        return plan_dir, state_dir, last_message_path

    def _build_args(
        self,
        plan_dir: Path,
        state_dir: Path,
        *,
        reply: str | None,
        dry_run: bool = False,
        json_output: bool = True,
        cwd: Path | None = None,
    ) -> argparse.Namespace:
        return argparse.Namespace(
            plan_dir=str(plan_dir),
            cwd=str(cwd if cwd is not None else REPO_ROOT),
            harness="codex",
            review_harness=None,
            state_dir=str(state_dir),
            json=json_output,
            dry_run=dry_run,
            unsafe_bypass=True,
            timeout=None,
            max_sessions=None,
            commit_mode=None,
            model=None,
            effort=None,
            note=None,
            allow_not_loop_ready=True,
            reply=reply,
        )

    def _run_capture(
        self,
        args: argparse.Namespace,
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = runner.run_from_args(args)
        return code, out.getvalue(), err.getvalue()

    def _run_suspend_grace_wait(
        self,
        *,
        settings: run_coordination_wait_models.MailboxWaitSettings,
        lease_fresh_from: float | None = None,
        lease_stale_from: float | None = None,
        reply_from: float | None = None,
        suspend_seconds: float = 3600.0,
    ) -> tuple[
        run_coordination_wait_models.MailboxWaitResult, float, list[float], list[float]
    ]:
        """Run a wait whose first poll sleep hides a machine suspend.

        The wall clock jumps ``suspend_seconds`` during the first sleep, so
        detection fires at monotonic 1.0 and the lease grace covers awake
        probes until ``1.0 + MAILBOX_REPLY_WAIT_SUSPEND_LEASE_GRACE_SECONDS``.
        The lease reads stale until ``lease_fresh_from``, stale again from
        ``lease_stale_from``, and the mailbox gains a reply at ``reply_from``;
        ``None`` means never. A supervised wait has no terminal instant, so a
        run that turns the lease fresh must also say when supervision stops.
        """
        question_id = "00000000-0000-0000-0000-000000000044"
        question = mailbox_models.MailboxMessage(
            seq=1,
            id=question_id,
            kind=mailbox_vocabulary.KIND_QUESTION,
            created_at="2026-07-24T12:00:00+00:00",
            text="Which option?",
        )
        reply = mailbox_models.MailboxMessage(
            seq=2,
            id="00000000-0000-0000-0000-000000000045",
            kind=mailbox_vocabulary.KIND_REPLY,
            created_at="2026-07-24T12:00:01+00:00",
            text="Option A",
            to=question_id,
        )
        mailbox_path = Path("/tmp/mailbox.jsonl")
        waiting_view = mailbox_snapshot.MailboxView(
            mailbox_path=mailbox_path,
            messages=(question,),
            last_seq=1,
        )
        replied_view = mailbox_snapshot.MailboxView(
            mailbox_path=mailbox_path,
            messages=(question, reply),
            last_seq=2,
        )
        lease_record = mailbox_models.MailboxLease(
            supervisor_id="00000000-0000-0000-0000-000000000046",
            updated_at="2026-07-24T12:00:00+00:00",
        )
        lease_path = Path("/tmp/mailbox-lease.json")
        fresh_lease = mailbox_models.MailboxLeaseView(
            lease_path=lease_path,
            lease=lease_record,
            fresh=True,
        )
        stale_lease = mailbox_models.MailboxLeaseView(
            lease_path=lease_path,
            lease=lease_record,
            fresh=False,
            reason=mailbox_constants.LEASE_EXPIRED,
        )
        epoch = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)
        now = [0.0]
        wall_jump = [0.0]
        probe_times: list[float] = []
        sleeps: list[float] = []

        def monotonic() -> float:
            return now[0]

        def wall_clock() -> datetime:
            return epoch + timedelta(seconds=now[0] + wall_jump[0])

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds
            if wall_jump[0] == 0.0:
                wall_jump[0] = suspend_seconds

        def read_lease(*args: object, **kwargs: object) -> object:
            probe_times.append(now[0])
            if lease_stale_from is not None and now[0] >= lease_stale_from:
                return stale_lease
            if lease_fresh_from is not None and now[0] >= lease_fresh_from:
                return fresh_lease
            return stale_lease

        def read_mailbox(*args: object, **kwargs: object) -> object:
            if reply_from is not None and now[0] >= reply_from:
                return replied_view
            return waiting_view

        with (
            mock.patch.object(
                mailbox,
                "mailbox_change_token",
                side_effect=lambda path: (now[0],),
            ),
            mock.patch.object(
                mailbox,
                "read_mailbox",
                side_effect=read_mailbox,
            ),
            mock.patch.object(
                mailbox_leases,
                "read_lease",
                side_effect=read_lease,
            ),
        ):
            result = run_coordination_mailbox_wait.wait_for_mailbox_reply(
                plan_dir=Path("/tmp/plan"),
                state_dir_arg=None,
                payload={},
                question_id=question_id,
                run_id="RUN-TEST",
                settings=settings,
                persistence=run_persistence._RunPersistence(
                    write_state=False,
                    append_events=False,
                ),
                started_monotonic=0.0,
                monotonic=monotonic,
                sleep=sleep,
                wall_clock=wall_clock,
            )
        return result, now[0], probe_times, sleeps

    @staticmethod
    def _question_context(last_message: str, last_message_path: Path) -> qna.QnAContext:
        return qna.QnAContext(
            plan_dir=Path("/tmp/plan"),
            state_dir=Path("/tmp/state"),
            state_path=Path("/tmp/state/state.json"),
            run_id="run-bounded",
            run_dir=None,
            pause_reason="blocked",
            pause_message="Need a choice.",
            pause_details={},
            harness="codex",
            model=None,
            model_source=None,
            effort=None,
            effort_source=None,
            session_id="1",
            next_pending_id="1",
            turn_index=2,
            artifact_dir=None,
            stdout_path=None,
            stderr_path=None,
            last_message_path=last_message_path,
            result_path=None,
            last_message=last_message,
        )


from tests.reply_flow_support_e2e import EndToEndReplyResumeCase  # noqa: E402,F401

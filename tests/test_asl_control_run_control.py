"""RunControlTests.

Split from tests/test_asl_control.py."""

from __future__ import annotations

import argparse
import unittest

from agent_session_loop import (
    config,
    run_control,
    run_selection,
)


class RunControlTests(unittest.TestCase):
    def test_run_control_state_toggles_and_consumes_stop_after_current(self) -> None:
        state = run_control.RunControlState()

        self.assertFalse(state.stop_after_current)
        self.assertEqual(
            {
                "stop_after_current": False,
                "abort_turn_requested": False,
                "abort_grace_seconds": None,
                "abort_reason": None,
                "tail_enabled": False,
                "next_harness": None,
                "implementation_overrides": {},
            },
            state.snapshot(),
        )
        requested = state.toggle_stop_after_current()
        self.assertEqual("request", requested.action)
        self.assertTrue(requested.stop_after_current)
        self.assertTrue(state.stop_after_current)

        canceled = state.toggle_stop_after_current()
        self.assertEqual("cancel", canceled.action)
        self.assertFalse(canceled.stop_after_current)
        self.assertFalse(state.stop_after_current)
        self.assertIsNone(state.consume_stop_after_current())

        state.toggle_stop_after_current()
        consumed = state.consume_stop_after_current()
        self.assertIsNotNone(consumed)
        assert consumed is not None
        self.assertEqual("consumed", consumed.action)
        self.assertFalse(consumed.stop_after_current)
        self.assertFalse(state.stop_after_current)

    def test_run_control_state_abort_request_is_idempotent(self) -> None:
        state = run_control.RunControlState()

        self.assertFalse(state.abort_turn_requested)
        self.assertIsNone(state.consume_abort_turn())

        requested = state.request_abort_turn(grace_seconds=45, reason="supervisor stop")
        self.assertIsNotNone(requested)
        assert requested is not None
        self.assertEqual("abort-requested", requested.action)
        self.assertTrue(requested.abort_requested)
        self.assertEqual(45, requested.abort_grace_seconds)
        self.assertEqual("supervisor stop", requested.abort_reason)
        self.assertEqual(45, state.abort_grace_seconds)
        self.assertEqual("supervisor stop", state.abort_reason)

        # A repeat cannot restart the window or emit a duplicate request.
        self.assertIsNone(state.request_abort_turn(grace_seconds=1, reason="again"))
        self.assertEqual(45, state.abort_grace_seconds)
        self.assertEqual("supervisor stop", state.abort_reason)

        self.assertEqual(
            {
                "abort_turn_requested": True,
                "abort_grace_seconds": 45,
                "abort_reason": "supervisor stop",
            },
            {
                key: value
                for key, value in state.snapshot().items()
                if key.startswith("abort")
            },
        )

    def test_run_control_state_abort_is_consumed_exactly_once(self) -> None:
        state = run_control.RunControlState()
        state.request_abort_turn(grace_seconds=10, reason="hurry")

        consumed = state.consume_abort_turn()
        self.assertIsNotNone(consumed)
        assert consumed is not None
        self.assertEqual("abort-consumed", consumed.action)
        # The consumer still learns what it has to act on.
        self.assertEqual(10, consumed.abort_grace_seconds)
        self.assertEqual("hurry", consumed.abort_reason)

        self.assertIsNone(state.consume_abort_turn())
        self.assertFalse(state.abort_turn_requested)
        self.assertIsNone(state.abort_grace_seconds)
        self.assertIsNone(state.abort_reason)

        # Stop-after-current is independent state.
        self.assertFalse(state.stop_after_current)

    def test_run_control_listener_passes_abort_consumption_through(self) -> None:
        state = run_control.RunControlState()
        state.request_abort_turn(grace_seconds=7, reason="stop now")
        actions: list[run_control.RunControlAction] = []
        listener = run_control.RunControlListener(
            enabled=False,
            state=state,
            on_action=actions.append,
        )

        consumed = listener.consume_abort_turn()

        self.assertIsNotNone(consumed)
        assert consumed is not None
        self.assertEqual("abort-consumed", consumed.action)
        self.assertEqual(7, consumed.abort_grace_seconds)
        self.assertEqual([consumed], actions)

        self.assertIsNone(listener.consume_abort_turn())
        self.assertEqual([consumed], actions)

    def test_run_control_state_tracks_tail_and_next_harness(self) -> None:
        state = run_control.RunControlState(current_harness="codex")

        status = state.request_status_snapshot()
        self.assertEqual("status", status.action)
        self.assertFalse(status.tail_enabled)
        self.assertIsNone(status.next_harness)

        enabled = state.toggle_tail()
        self.assertEqual("tail-enabled", enabled.action)
        self.assertTrue(enabled.tail_enabled)
        self.assertTrue(state.tail_enabled)

        disabled = state.toggle_tail()
        self.assertEqual("tail-disabled", disabled.action)
        self.assertFalse(disabled.tail_enabled)
        self.assertFalse(state.tail_enabled)

        self.assertIsNone(state.select_harness("codex"))
        selected = state.select_harness("claude")
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual("harness-selected", selected.action)
        self.assertEqual("claude", selected.next_harness)
        self.assertEqual("claude", state.next_harness)
        self.assertIsNone(state.select_harness("claude"))

    def test_run_control_state_sets_and_clears_harness_overrides(self) -> None:
        state = run_control.RunControlState(current_harness="codex")

        set_action = state.set_implementation_model(
            target_harness="claude",
            model=run_control.OverrideOperation.set("claude-sonnet-4-5"),
            effort=run_control.OverrideOperation.set("high"),
        )

        self.assertIsNotNone(set_action)
        assert set_action is not None
        self.assertEqual("implementation-model-updated", set_action.action)
        self.assertEqual("claude", set_action.target_harness)
        self.assertEqual(("model", "effort"), set_action.changed_fields)
        self.assertEqual(
            {
                "claude": {
                    "model": "claude-sonnet-4-5",
                    "effort": "high",
                }
            },
            state.implementation_overrides,
        )
        self.assertIsNone(
            state.set_implementation_model(
                target_harness="claude",
                model=run_control.OverrideOperation.set("claude-sonnet-4-5"),
            )
        )

        clear_model = state.set_implementation_model(
            target_harness="claude",
            model=run_control.OverrideOperation.clear(),
        )
        self.assertIsNotNone(clear_model)
        assert clear_model is not None
        self.assertEqual(("model",), clear_model.changed_fields)
        self.assertEqual(
            {"claude": {"effort": "high"}},
            state.implementation_overrides,
        )

        clear_effort = state.set_implementation_model(
            target_harness="claude",
            effort=run_control.OverrideOperation.clear(),
        )
        self.assertIsNotNone(clear_effort)
        self.assertEqual({}, state.implementation_overrides)

    def test_run_control_state_defers_default_target_until_transition(self) -> None:
        state = run_control.RunControlState(current_harness="codex")
        selected = state.select_harness("claude")
        self.assertIsNotNone(selected)

        action = state.set_implementation_model(
            model=run_control.OverrideOperation.set("claude-opus-4-1"),
        )

        self.assertIsNotNone(action)
        assert action is not None
        self.assertEqual("claude", action.target_harness)
        self.assertEqual(
            {"claude": {"model": "claude-opus-4-1"}},
            action.implementation_overrides,
        )
        explicit = state.set_implementation_model(
            target_harness="codex",
            effort=run_control.OverrideOperation.set("xhigh"),
        )
        self.assertIsNotNone(explicit)
        assert explicit is not None
        self.assertEqual("codex", explicit.target_harness)
        self.assertEqual(
            {
                "claude": {"model": "claude-opus-4-1"},
                "codex": {"effort": "xhigh"},
            },
            state.implementation_overrides,
        )

    def test_runner_model_resolution_prioritizes_controls_and_isolates_review(
        self,
    ) -> None:
        args = argparse.Namespace(
            harness="codex",
            harness_model="gpt-5-flag",
            review_harness_model="claude-review",
            effort="medium",
        )
        overrides = {
            "codex": {"model": "gpt-5-control", "effort": "xhigh"},
            "claude": {"model": "claude-control", "effort": "high"},
        }

        self.assertEqual(
            "gpt-5-control",
            run_selection._requested_model(
                args,
                harness="codex",
                implementation_overrides=overrides,
            ),
        )
        self.assertEqual(
            "xhigh",
            run_selection._requested_effort(
                args,
                harness="codex",
                implementation_overrides=overrides,
            ),
        )
        selected = run_selection._selected_model_effort_payload(
            args,
            harness="codex",
            implementation_overrides=overrides,
        )
        self.assertEqual("gpt-5-control", selected["model"])
        self.assertEqual(config.MODEL_SOURCE_CONTROL, selected["model_source"])
        self.assertEqual("xhigh", selected["effort"])
        self.assertEqual(config.EFFORT_SOURCE_CONTROL, selected["effort_source"])

        cleared = run_selection._selected_model_effort_payload(
            args,
            harness="codex",
            implementation_overrides={},
        )
        self.assertEqual("gpt-5-flag", cleared["model"])
        self.assertEqual(config.MODEL_SOURCE_FLAG, cleared["model_source"])
        self.assertEqual("medium", cleared["effort"])
        self.assertEqual(config.EFFORT_SOURCE_FLAG, cleared["effort_source"])

        review = run_selection._selected_model_effort_payload(
            args,
            harness="claude",
            is_review_turn=True,
            implementation_overrides=overrides,
        )
        self.assertEqual("claude-review", review["model"])
        self.assertEqual(config.MODEL_SOURCE_FLAG, review["model_source"])
        self.assertEqual("medium", review["effort"])
        self.assertEqual(config.EFFORT_SOURCE_FLAG, review["effort_source"])

    def test_override_operations_keep_unchanged_set_and_clear_distinct(
        self,
    ) -> None:
        self.assertEqual(
            {"operation": "unchanged", "value": None},
            run_control.OverrideOperation.unchanged().to_payload(),
        )
        self.assertEqual(
            {"operation": "set", "value": "gpt-5.4"},
            run_control.OverrideOperation.set("gpt-5.4").to_payload(),
        )
        self.assertEqual(
            {"operation": "clear", "value": None},
            run_control.OverrideOperation.clear().to_payload(),
        )
        with self.assertRaises(ValueError):
            run_control.OverrideOperation("set")
        with self.assertRaises(ValueError):
            run_control.OverrideOperation("clear", "gpt-5.4")

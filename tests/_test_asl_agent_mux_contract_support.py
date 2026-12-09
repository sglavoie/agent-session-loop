"""Shared helper for the AgentMux contract tests."""

from __future__ import annotations

from agent_session_loop import agent_mux_contract as contract


def reasons(violations: list[contract.Violation]) -> set[str]:
    return {violation.reason for violation in violations}

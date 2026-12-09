"""Copilot harness constants, audit flags and transports (one-shot and ACP)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from . import copilot_acp, guidance_delivery
from .harnesses import (
    HarnessTransport,
    StreamName,
    _OutputProcessor,
    _read_last_message,
)

#: Copilot tools that read or search. Verified against the installed CLI rather
#: than inferred from its help text, because an unknown name in
#: ``--available-tools`` silently yields an agent with no tools at all.
COPILOT_AUDIT_TOOLS = "view,rg,glob"

#: Copilot tool families denied outright. Denial beats any allow rule, so these
#: hold even if a future default widens ``--available-tools``.
COPILOT_AUDIT_DENIED_TOOLS = ("write", "shell", "url")

#: The bypass flag a worker turn is launched with, named here because the ACP
#: permission responder reads it back off argv to decide what it may answer.
COPILOT_ALLOW_ALL_TOOLS = "--allow-all-tools"


def _audit_remote_flags(executable: str, env: Mapping[str, str] | None) -> list[str]:
    """Keep audits local across Copilot's 1.0.103 remote-option change.

    Reprobe rather than reuse the executable cache: the npm loader can update
    its package between turns without changing the loader's file identity.
    Unknown versions retain the legacy restrictions and fail closed if those
    flags are unsupported, rather than silently dropping the restrictions.
    """
    from . import harness_version_probe

    probe = harness_version_probe.probe_executable(
        "copilot", executable, env=env, use_cache=False
    )
    if probe.version and harness_version_probe.version_key(probe.version) >= (
        1,
        0,
        103,
    ):
        # Prompt-mode sessions cannot enable incoming remote control. History
        # sync is separate and still needs an explicit per-run refusal.
        return ["--sync-session=off"]
    return ["--no-remote", "--no-remote-export"]


def _decline_active_steer(
    request: guidance_delivery.GuidanceRequest,
) -> guidance_delivery.GuidanceOutcome:
    """Copilot's answer to a live steer, which is a considered "no".

    Neither copilot transport exposes a same-turn steer. The one-shot form
    takes its whole prompt on argv and has nowhere to put a second one; the ACP
    form holds a conversation, but the only in-turn control it offers is
    cancellation, and cancelling a turn to say something to it would destroy
    the work the guidance was meant to redirect.

    Declining explicitly is the point: it turns a silent ``harness-unsupported``
    into ``unsupported-active-steer``, which says the harness was asked and the
    answer is next turn. The guidance stays deliverable, and the next turn's
    prompt carries it.
    """
    del request
    return guidance_delivery.deferred(guidance_delivery.REASON_UNSUPPORTED_ACTIVE_STEER)


class _CopilotOneShotTransport(HarnessTransport):
    """The audit turn's transport: no conversation, only a steer to decline."""

    def output_processor(self) -> _OutputProcessor:
        return _OutputProcessor()

    def guidance_transport(self) -> guidance_delivery.GuidanceTransport | None:
        return _decline_active_steer


class _CopilotAcpOutputProcessor(_OutputProcessor):
    """Render one ACP conversation as the turn's readable stdout.

    Thin by design: every decision about the protocol lives in the session, and
    this only routes stdout into it and reports what it learned. stderr is left
    alone, because copilot writes its own diagnostics there in prose.
    """

    def __init__(self, session: copilot_acp.CopilotAcpSession) -> None:
        self._session = session

    @property
    def final_result_seen(self) -> bool:
        # The stop reason is copilot's terminal record, and it is as
        # authoritative as claude's ``result`` record: the turn is over even if
        # the process has not exited yet.
        return self._session.stop_reason is not None

    @property
    def observed_model(self) -> str | None:
        return self._session.observed_model

    def process_chunk(self, stream_name: StreamName, text: str) -> str:
        if stream_name != "stdout":
            return text
        rendered = self._session.feed(text)
        if text and not text.endswith("\n"):
            # The reader hands over whatever ``readline`` produced, and that
            # only lacks a trailing newline at EOF -- so this is the agent's
            # last word. Flushing it is what keeps prose printed on the way out
            # of the process from sitting in the decoder's buffer unlogged.
            rendered += self._session.flush()
        return rendered

    def last_message(
        self,
        *,
        stdout: str,
        stderr: str,
        last_message_path: Path | None,
    ) -> str:
        # The protocol streams the assistant message directly, so the
        # reassembled text is preferred over whatever prose the one-shot form
        # used to leave on stdout.
        final = self._session.final_message
        if final:
            return final if final.endswith("\n") else f"{final}\n"
        del stderr
        return _read_last_message(last_message_path) or stdout


class _CopilotAcpTransport(HarnessTransport):
    """The adapter's handle on one live copilot ACP conversation."""

    def __init__(self, session: copilot_acp.CopilotAcpSession) -> None:
        self.session = session
        self._processor = _CopilotAcpOutputProcessor(session)

    def output_processor(self) -> _OutputProcessor:
        return self._processor

    def guidance_transport(self) -> guidance_delivery.GuidanceTransport | None:
        return _decline_active_steer

    def interrupt(self) -> bool:
        return self.session.cancel()

    def shutdown(self) -> None:
        # No cancel here, like the claude transport and unlike the app-server.
        # By the time the harness reaches its ``finally`` the process has been
        # waited on and the stdout readers abandoned, so a cancellation sent
        # from here would have nothing left to stop and no reader to observe
        # the ``cancelled`` stop reason it exists to produce. The execution
        # window sends it, where both are still true.
        self.session.shutdown()

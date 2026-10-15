from __future__ import annotations

import sqlite3

import pytest

from austere.app import repl as repl_module
from austere.app.attachments import PromptSubmission
from austere.app.repl import (
    _print_exit_resume_hint as _session_print_exit_resume_hint,
)
from austere.app.repl import (
    _print_repl_error,
)
from austere.app.repl import (
    _refresh_session_status as _session_refresh_session_status,
)
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.retry import LLMRetryExhaustedError
from austere.core.orchestration.engine import GraphEngine, StepLimitExceeded
from austere.core.runtime.step import Step, StepOutput
from tests.helpers.repl_commands import (
    RecordingReplUI,
    SinglePromptReplUI,
    SubmissionReplUI,
    _handle_command,
    _install_compact_llm,
    _runtime,
    _session,
)


def _print_exit_resume_hint(runtime: AgentRuntimeV2, frontend) -> None:
    _session_print_exit_resume_hint(_session(runtime), frontend)


def _refresh_session_status(runtime: AgentRuntimeV2, frontend) -> None:
    _session_refresh_session_status(_session(runtime), frontend)


def test_unshown_retry_exhaustion_prints_error_then_resume_hint(tmp_path):
    frontend = RecordingReplUI()

    _print_repl_error(
        LLMRetryExhaustedError("LLM request failed after 6 attempts."), _session(_runtime(tmp_path)), frontend
    )

    assert frontend.notice_codes == ["turn.error", "turn.resume_failed_node"]
    assert frontend.error_messages == ["LLM request failed after 6 attempts."]
    assert frontend.info_messages == ["Use /resume to retry from the failed node."]


def test_step_limit_prints_error_then_redirect_hint(tmp_path):
    # Core reports only the limit; the slash-command hint belongs to the REPL.
    frontend = RecordingReplUI()

    _print_repl_error(
        StepLimitExceeded("graph exceeded max_auto_steps=3 before it paused, stopped, or completed."),
        _session(_runtime(tmp_path)),
        frontend,
    )

    assert frontend.error_messages == ["graph exceeded max_auto_steps=3 before it paused, stopped, or completed."]
    assert frontend.info_messages == [
        "Send a new prompt to redirect, or type /resume to keep running from where it stopped."
    ]


def test_regular_errors_print_only_the_error(tmp_path):
    frontend = RecordingReplUI()

    _print_repl_error(RuntimeError("boom"), _session(_runtime(tmp_path)), frontend)

    assert frontend.notice_codes == ["turn.error"]
    assert frontend.error_messages == ["boom"]


class _RetryExhaustedLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        raise LLMRetryExhaustedError("LLM request failed after 3 attempts due to repeated transient errors")
        yield  # pragma: no cover - makes this an async generator


@pytest.mark.asyncio
async def test_failed_node_error_is_not_printed_again_after_node_failed(tmp_path):
    # NODE_FAILED already rendered the error block; the REPL only adds the
    # next step, never a second copy of the same error.
    runtime = _runtime(tmp_path)
    _install_compact_llm(runtime, _RetryExhaustedLLM())
    session = _session(runtime)
    frontend = SubmissionReplUI([PromptSubmission(text="hello"), PromptSubmission(text="/exit")])

    await repl_module.repl_v2(session, frontend)

    assert runtime.run.state.steps[-1].output.error.startswith("LLMRetryExhaustedError")
    assert frontend.error_messages == []
    assert frontend.notice_codes == ["turn.resume_failed_node"]


class _NodeFailureLLM:
    async def generate_stream(self, messages, tools=None, **kwargs):
        raise RuntimeError("node boom")
        yield  # pragma: no cover - makes this an async generator


@pytest.mark.asyncio
async def test_checkpoint_failure_after_a_failed_node_is_still_printed(tmp_path, monkeypatch):
    # The engine checkpoints after a failed node; a save error raised there
    # replaces the node's exception in flight. Only the node error reached the
    # frontend as NODE_FAILED, so the save error must still be printed.
    original = GraphEngine._checkpoint
    raised = []

    def checkpoint(self, run, checkpoint):
        if run.state.steps and run.state.steps[-1].output.error and not raised:
            raised.append(True)
            raise sqlite3.OperationalError("database is locked")
        return original(self, run, checkpoint)

    monkeypatch.setattr(GraphEngine, "_checkpoint", checkpoint)
    runtime = _runtime(tmp_path)
    _install_compact_llm(runtime, _NodeFailureLLM())
    frontend = SubmissionReplUI([PromptSubmission(text="hello"), PromptSubmission(text="/exit")])

    await repl_module.repl_v2(_session(runtime), frontend)

    assert raised == [True]
    assert runtime.run.state.steps[-1].output.error == "RuntimeError: node boom"
    assert frontend.error_messages == ["database is locked"]


def test_print_exit_resume_hint_includes_runtime_resume_command_base(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.id = "run-hint"
    runtime.options.resume_command_base = (
        "austere",
        "--run-store",
        "sqlite",
        "--run-store-path",
        str(tmp_path / "runs"),
    )
    frontend = RecordingReplUI()

    _print_exit_resume_hint(runtime, frontend)

    # Wording and quoting are the frontend's job; the REPL hands over the view.
    assert frontend.info_messages == []
    [hint] = frontend.exit_hints
    assert hint.resumable
    assert hint.command_argv == (
        "austere",
        "--run-store",
        "sqlite",
        "--run-store-path",
        str(tmp_path / "runs"),
        "--resume",
        "run-hint",
    )


def test_refresh_session_status_pushes_context_numbers_to_the_frontend(tmp_path):
    # The TUI reads context usage live off the session, but the ReplUI protocol
    # snapshot still carries it — non-TUI frontends have no live channel.
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=75,
                truncation_report=TruncationReport(original_tokens=90, final_tokens=75, overflow_tokens=15),
            ),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )
    frontend = RecordingReplUI()

    _refresh_session_status(runtime, frontend)

    assert frontend.status == {
        "context_tokens": 75,
        "context_limit_tokens": 160000,
        "context_overflow_tokens": 15,
        "task_panel": (),
    }


@pytest.mark.asyncio
async def test_repl_top_level_prompt_enables_rollback_shortcut(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = SinglePromptReplUI("/exit")

    await repl_module.repl_v2(_session(runtime), frontend)

    assert frontend.rollback_shortcut_flags == [True]


@pytest.mark.asyncio
async def test_bare_exit_command_exits(tmp_path):
    runtime = _runtime(tmp_path)
    frontend = RecordingReplUI()

    result = await _handle_command("exit", runtime, frontend)

    assert result == "exit"
    assert [hint.resumable for hint in frontend.exit_hints] == [True]

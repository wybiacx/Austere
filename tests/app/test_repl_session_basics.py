from __future__ import annotations

import pytest

from austere.app import repl as repl_module
from austere.app.repl import (
    _format_repl_error,
)
from austere.app.repl import (
    _print_exit_resume_hint as _session_print_exit_resume_hint,
)
from austere.app.repl import (
    _refresh_session_status as _session_refresh_session_status,
)
from austere.app.runtime import AgentRuntimeV2
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.retry import LLMRetryExhaustedError
from austere.core.orchestration.engine import StepLimitExceeded
from austere.core.runtime.step import Step, StepOutput
from tests.helpers.repl_commands import (
    RecordingReplUI,
    SinglePromptReplUI,
    _handle_command,
    _runtime,
    _session,
)


def _print_exit_resume_hint(runtime: AgentRuntimeV2, frontend) -> None:
    _session_print_exit_resume_hint(_session(runtime), frontend)


def _refresh_session_status(runtime: AgentRuntimeV2, frontend) -> None:
    _session_refresh_session_status(_session(runtime), frontend)


def test_format_repl_error_adds_resume_hint_for_llm_retry_exhaustion():
    message = _format_repl_error(LLMRetryExhaustedError("LLM request failed after 6 attempts."))

    assert "LLM request failed after 6 attempts." in message
    assert "Use /resume to retry from the failed node." in message


def test_format_repl_error_adds_resume_hint_for_step_limit():
    # Core reports only the limit; the slash-command hint belongs to the REPL.
    message = _format_repl_error(
        StepLimitExceeded("graph exceeded max_auto_steps=3 before it paused, stopped, or completed.")
    )

    assert message == (
        "graph exceeded max_auto_steps=3 before it paused, stopped, or completed. "
        "Send a new prompt to redirect, or type /resume to keep running from where it stopped."
    )


def test_format_repl_error_leaves_regular_errors_unchanged():
    assert _format_repl_error(RuntimeError("boom")) == "boom"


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

    expected_resume = f"austere --run-store sqlite --run-store-path {tmp_path / 'runs'} --resume run-hint"
    assert frontend.info_messages == [
        "Goodbye. You can resume this run with:",
        expected_resume,
    ]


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
    assert frontend.info_messages[0] == "Goodbye. You can resume this run with:"

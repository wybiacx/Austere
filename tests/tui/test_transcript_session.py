import asyncio
import logging
import sys
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from austere.app.repl import _load_for_resume
from austere.app.session import SessionCommandResult
from austere.app.views import ReplayMessage, ReplayView, ResumeHintView
from austere.tui.adapter import TerminalAdapter
from austere.tui.console import interactive_terminal
from austere.tui.session import TerminalPresentation, routed_output
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block


def _text(store):
    return "\n".join("".join(text for _style, text in row) for block in store.blocks for row in render_block(block, 80))


@pytest.mark.asyncio
async def test_application_failure_wakes_input_waiter_instead_of_starting_another_app(monkeypatch):
    from tests.helpers.tui_input_app import _controller

    controller = _controller()

    async def fail(**_kwargs):
        raise RuntimeError("renderer failed")

    monkeypatch.setattr(controller._app, "run_async", fail)
    controller.start()
    try:
        with pytest.raises(RuntimeError, match="renderer failed"):
            await asyncio.wait_for(controller.next_submission(), 2)
    finally:
        await controller.stop()


@pytest.mark.parametrize(
    "stdin,stdout,term,expected",
    [
        (True, True, "xterm", True),
        (True, False, "xterm", False),
        (False, True, "xterm", False),
        (True, True, "dumb", False),
    ],
)
def test_fullscreen_requires_both_streams_and_capable_terminal(monkeypatch, stdin, stdout, term, expected):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: stdin))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)
    monkeypatch.setenv("TERM", term)
    assert interactive_terminal() is expected


def test_replace_and_clear_use_presentation_not_append_only_scrollback(recording_console):
    presentation = TerminalPresentation()
    recording_console.transcript = presentation.store
    recording_console.print("obsolete")
    view = ReplayView((ReplayMessage("user", "restored"),))
    presentation.replace(view)
    presentation.replace(view)
    assert "obsolete" not in _text(presentation.store)
    assert _text(presentation.store).count("restored") == 1
    presentation.replace(None)
    assert presentation.store.blocks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_before_first_render", [True, False])
async def test_bootstrap_notices_survive_initial_resume_but_not_later_replacements(
    recording_console, monkeypatch, resume_before_first_render
):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    view = ReplayView((ReplayMessage("user", "restored history"),))
    session = SimpleNamespace(
        load_run=AsyncMock(return_value=SessionCommandResult("ok", "loaded run")),
        replay_view=lambda: view,
    )
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        frontend = TerminalAdapter()
        with frontend.output_session():
            frontend.print_info("sandbox unavailable; using host mode")
            async with frontend.interactive_session():
                rendered = asyncio.Event()
                frontend._controller._app.after_render += lambda _app: rendered.set()
                frontend.print_info("startup banner")
                if resume_before_first_render:
                    await _load_for_resume(session, "saved-run", frontend)
                    assert not rendered.is_set()
                    text = _text(frontend.presentation.store)
                    assert text.count("sandbox unavailable; using host mode") == 1
                    assert text.index("restored history") < text.index("sandbox unavailable")
                    assert "startup banner" not in text
                await asyncio.wait_for(rendered.wait(), 2)
                assert "sandbox unavailable" in _text(frontend.presentation.store)
                assert recording_console.file.getvalue() == ""
                # A manual resume after startup must not resurrect old notices.
                await _load_for_resume(session, "another-run", frontend)
                assert "sandbox unavailable" not in _text(frontend.presentation.store)
                assert _text(frontend.presentation.store).count("restored history") == 1
                frontend.replace_transcript(None)
                assert frontend.presentation.store.blocks == []


@pytest.mark.asyncio
async def test_clear_before_first_render_discards_bootstrap_notices(recording_console, monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        frontend = TerminalAdapter()
        with frontend.output_session():
            frontend.print_info("startup warning")
            async with frontend.interactive_session():
                frontend.replace_transcript(None)
                frontend.replace_transcript(ReplayView((ReplayMessage("user", "new history"),)))
                text = _text(frontend.presentation.store)
                assert "new history" in text
                assert "startup warning" not in text


def test_text_fallback_still_prints_replay_and_clear_emits_no_control_codes(recording_console):
    presentation = TerminalPresentation()
    presentation.replace(ReplayView((ReplayMessage("user", "restored"),)))
    before = recording_console.file.getvalue()
    presentation.replace(None)
    assert recording_console.file.getvalue() == before
    assert "restored" in before and "\x1b[?1049" not in before


@pytest.mark.asyncio
async def test_incidental_output_and_prebound_logging_are_routed_and_restored(monkeypatch):
    out, err = StringIO(), StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    logger = logging.getLogger("austere.test.transcript")
    handler = logging.StreamHandler(err)
    logger.addHandler(handler)
    logger.propagate = False
    store = TranscriptStore()
    try:
        with routed_output(store):
            print("stdout line")
            logger.warning("warning line")
            await asyncio.to_thread(print, "thread line")
            print("partial", end="")
        assert sys.stdout is out and sys.stderr is err
        assert handler.stream is err
        assert out.getvalue() == err.getvalue() == ""
        text = _text(store)
        assert all(value in text for value in ("stdout line", "warning line", "thread line", "partial"))
    finally:
        logger.removeHandler(handler)
        logger.propagate = True


def test_bootstrap_failure_does_not_lose_warnings(recording_console, monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    presentation = TerminalPresentation()
    with pytest.raises(ValueError), presentation.output_session():
        recording_console.print("startup warning")
        assert recording_console.file.getvalue() == ""
        raise ValueError("startup failed")
    assert recording_console.transcript is None
    assert "startup warning" in recording_console.file.getvalue()


@pytest.mark.asyncio
async def test_exit_hint_is_printed_only_after_terminal_release(recording_console, monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        frontend = TerminalAdapter()
        with frontend.output_session():
            frontend.print_info("startup warning")
            async with frontend.interactive_session():
                frontend.print_info("chat content")
                frontend.print_exit_hint(
                    ResumeHintView(run_id="run-1", resumable=True, command_argv=("austere", "--resume", "run-1"))
                )
                assert recording_console.file.getvalue() == ""
                assert frontend.presentation.exit_hint is not None
            assert frontend._controller is None
            assert not frontend.presentation.active
            output = recording_console.file.getvalue()
            assert "Goodbye" in output and "austere --resume run-1" in output
            assert "chat content" not in output and "startup warning" not in output
            assert "startup warning" in _text(frontend.presentation.store)
        assert recording_console.transcript is None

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

from austere.app.attachments import AttachmentSpec, PromptSubmission
from austere.app.repl import _handle_command, _load_for_resume
from austere.app.replay import ReplayUserPrompt, ReplayView
from austere.app.session import AgentSession, SessionCommandResult
from austere.app.views import ResumeHintView
from austere.tui.adapter import TerminalAdapter
from austere.tui.console import interactive_terminal
from austere.tui.session import NoticeLogHandler, TerminalPresentation, routed_output
from austere.tui.transcript.model import TranscriptStore
from tests.helpers.repl_commands import _runtime
from tests.helpers.tui_input_app import _controller
from tests.helpers.tui_transcript import _text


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
    view = ReplayView((ReplayUserPrompt("restored"),))
    presentation.replace(view)
    presentation.replace(view)
    assert "obsolete" not in _text(presentation.store)
    assert _text(presentation.store).count("restored") == 1
    presentation.replace(None)
    assert presentation.store.blocks == []


def test_resume_and_rollback_keep_the_details_mode_and_clear_drops_it(recording_console):
    # D51: summary/detail is the reader's mode. Swapping in a resumed or
    # rolled-back history keeps it; a new conversation starts in summaries.
    presentation = TerminalPresentation()
    recording_console.transcript = presentation.store
    presentation.store.set_expanded(True)
    presentation.replace(ReplayView((ReplayUserPrompt("restored"),)))
    assert presentation.store.expanded
    presentation.replace(None)
    assert not presentation.store.expanded


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [40, 80])
async def test_clear_restores_startup_home_and_drops_queued_input(recording_console, tmp_path, monkeypatch, width):
    monkeypatch.setattr("austere.tui.layout.text.random.choice", lambda pool: pool[0])
    recording_console.width = width
    runtime = _runtime(tmp_path)
    session = AgentSession(runtime, model="initial-model")
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store
    controller = frontend._controller = _controller(transcript=store)
    frontend.bind_session(session)
    app = controller._app
    frontend.print_banner(session.model, reasoning=session.reasoning)
    startup = _text(store)
    attachment = AttachmentSpec(data=b"image", kind="image", mime_type="image/png")
    pending = [attachment]

    runtime.run.state.data["tasks"] = {"items": {"1": {"id": "1", "status": "pending", "subject": "old todo"}}}
    frontend.apply_status(session.status())
    for index in range(30):
        frontend.print_info(f"obsolete {index}")
    store.set_expanded(True)
    controller.details.flash_hint(controller.invalidate)
    controller.viewport.visible(80, 5)
    controller.viewport.home()
    frontend.print_info("unread old content")
    assert controller.viewport.unread
    controller._submit(PromptSubmission(text="queued old input", attachments=(attachment,)))
    controller._draft_attachments["[image #1]"] = attachment
    controller._buffer.text = "old draft [image #1]"
    frontend.presentation.preserve_bootstrap()
    frontend.print_info("/clear")

    old_id = runtime.run.id
    session._model_switching = True
    await _handle_command("/clear", session, frontend, pending_attachments=pending)
    assert runtime.run.id == old_id
    assert pending == [attachment]
    assert controller.pending() == ["queued old input"]
    assert controller._buffer.text == "old draft [image #1]"
    assert "obsolete" in _text(store)

    session._model_switching = False
    await _handle_command("/clear", session, frontend, pending_attachments=pending)

    assert runtime.run.id != old_id
    assert _text(store) == startup
    assert not store.expanded
    assert controller.details.hint == ""
    assert controller.viewport.following and not controller.viewport.unread
    assert controller._app is app
    assert controller._buffer.text == ""
    assert controller._draft_attachments == {}
    assert controller.pending() == []
    assert pending == []
    assert frontend._status["task_panel"] == ()
    assert frontend._status["context_tokens"] == 0
    assert frontend.presentation._bootstrap_blocks == ()

    session.model, session.reasoning, session.mcp_enabled = "current-model", "high", True
    session.cycle_approval_mode()
    approval = session.approval_mode_label()
    await _handle_command("/clear", session, frontend)
    home = _text(store)
    assert home.count("austere") == 1
    assert "current-model" in home and "initial-model" not in home
    assert "high" in home and "mcp" in home
    assert session.approval_mode_label() == approval
    await _handle_command("/clear", session, frontend)
    assert _text(store) == home
    controller._submit("fresh prompt")
    assert await controller.next_submission() == PromptSubmission(text="fresh prompt")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command,hidden",
    [
        ("/model", True),
        (" /MODEL ", True),
        ("/model invalid", True),
        ("/effort", True),
        (" /EFFORT   Quick pass ", True),
        ("/effort high extra", True),
        ("/models", False),
        ("/effortless", False),
        ("discuss /effort", False),
        ("/help", False),
    ],
)
async def test_model_commands_only_hide_their_fullscreen_echo(recording_console, monkeypatch, command, hidden):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store
    controller = frontend._controller = _controller(transcript=store)
    attachment = AttachmentSpec(data=b"image", kind="image", mime_type="image/png")
    submission = PromptSubmission(text=command, attachments=(attachment,))
    controller._submit(submission)
    try:
        assert await frontend.read_submission() == submission
    finally:
        frontend._end_turn()
    if hidden:
        assert store.blocks == []
    else:
        assert command in _text(store)
    assert controller.pending() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command,echoed", [("hello there", True), ("/model", False), ("/effort high", False)])
async def test_submitted_echo_is_painted_before_the_turn_starts(recording_console, monkeypatch, command, echoed):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    frontend = TerminalAdapter()
    store = recording_console.transcript = frontend.presentation.store
    controller = frontend._controller = _controller(transcript=store)
    painted: list[str] = []
    monkeypatch.setattr(controller, "request_urgent_redraw", lambda app=None: painted.append(_text(store)))
    controller._submit(PromptSubmission(text=command))
    try:
        await frontend.read_submission()
    finally:
        frontend._end_turn()
    if echoed:
        assert len(painted) == 1 and command in painted[0]
    else:
        assert painted == []


@pytest.mark.asyncio
async def test_clear_text_frontend_keeps_confirmation_without_redrawing_banner(recording_console, tmp_path):
    frontend = TerminalAdapter()
    session = AgentSession(_runtime(tmp_path), model="not-a-banner")
    await _handle_command("/clear", session, frontend)
    output = recording_console.export_text()
    assert "conversation cleared." in output
    assert "not-a-banner" not in output
    assert "\x1b[?1049" not in recording_console.file.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_before_first_render", [True, False])
async def test_bootstrap_notices_survive_initial_resume_but_not_later_replacements(
    recording_console, monkeypatch, resume_before_first_render
):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    view = ReplayView((ReplayUserPrompt("restored history"),))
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
                frontend.replace_transcript(ReplayView((ReplayUserPrompt("new history"),)))
                text = _text(frontend.presentation.store)
                assert "new history" in text
                assert "startup warning" not in text


def test_text_fallback_still_prints_replay_and_clear_emits_no_control_codes(recording_console):
    presentation = TerminalPresentation()
    presentation.replace(ReplayView((ReplayUserPrompt("restored"),)))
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
        assert handler.stream is err and handler in logger.handlers
        assert not any(isinstance(h, NoticeLogHandler) for h in (*logger.handlers, *logging.getLogger().handlers))
        assert out.getvalue() == err.getvalue() == ""
        text = _text(store)
        assert all(value in text for value in ("stdout line", "warning  warning line", "thread line", "partial"))
    finally:
        logger.removeHandler(handler)
        logger.propagate = True


@pytest.mark.asyncio
async def test_log_records_shrink_to_one_line_when_a_log_file_has_the_details(monkeypatch):
    out, err = StringIO(), StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    austere_logger = logging.getLogger("austere.test.notice")
    console_handler = logging.StreamHandler(err)
    console_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    austere_logger.addHandler(console_handler)
    third_party = logging.getLogger("thirdparty.test.notice")
    store = TranscriptStore()
    try:
        # A log file holds the full records, so the screen keeps one line.
        with routed_output(store, details_in_file=True):
            try:
                raise RuntimeError("boom")
            except RuntimeError:
                austere_logger.warning("checkpoint failed\nsecond line", exc_info=True)
            # No handler of its own: without the root notice handler this
            # would fall through to logging.lastResort on raw stderr.
            third_party.warning("library complaint")
            await asyncio.to_thread(austere_logger.warning, "from a worker thread")
            await asyncio.sleep(0)
            austere_logger.info("below the notice level")
        assert out.getvalue() == err.getvalue() == ""
        lines = [line for line in _text(store).splitlines() if line.strip()]
        assert [line.strip() for line in lines] == [
            "warning  checkpoint failed",
            "warning  library complaint",
            "warning  from a worker thread",
        ]
        assert console_handler in austere_logger.handlers
    finally:
        austere_logger.removeHandler(console_handler)


@pytest.mark.asyncio
async def test_without_a_log_file_warnings_keep_message_and_traceback(monkeypatch):
    # The terminal is the only place left for the diagnosis: shrinking it to
    # one line would lose the exception type, cause and stack for good.
    out, err = StringIO(), StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    logger = logging.getLogger("austere.test.nofile")
    store = TranscriptStore()
    with routed_output(store):
        try:
            raise ValueError("disk quota exceeded")
        except ValueError:
            logger.warning("checkpoint failed\nwhile saving run-1", exc_info=True)
    text = _text(store)
    assert out.getvalue() == err.getvalue() == ""
    assert "warning  checkpoint failed" in text
    assert "while saving run-1" in text
    assert "Traceback (most recent call last):" in text
    assert "ValueError: disk quota exceeded" in text
    assert "\x1b[" not in text


def test_bootstrap_warnings_render_as_notices_before_the_ui_exists(recording_console, monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    logger = logging.getLogger("austere.test.bootstrap")
    stderr_handler = logging.StreamHandler(sys.stderr)
    logger.addHandler(stderr_handler)
    presentation = TerminalPresentation()
    try:
        with presentation.output_session():
            logger.warning("MCP server slow to start")
            assert stderr_handler not in logger.handlers
        assert stderr_handler in logger.handlers
        assert "warning  MCP server slow to start" in recording_console.export_text()
    finally:
        logger.removeHandler(stderr_handler)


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

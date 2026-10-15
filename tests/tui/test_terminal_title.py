from __future__ import annotations

import asyncio
from contextlib import contextmanager
from io import StringIO
from types import SimpleNamespace

import pytest

from austere.core.tools.flow.policy import PolicySet
from austere.tui import console as console_module
from austere.tui import session as session_module
from austere.tui.adapter import TerminalAdapter


class _TerminalStream(StringIO):
    def isatty(self):
        return True


@pytest.fixture
def title_stream(monkeypatch, recording_console):
    monkeypatch.setenv("TERM", "xterm-256color")
    stream = _TerminalStream()
    console_module.set_console(console_module.create_console(file=stream, force_terminal=True, legacy_windows=False))
    return stream


def test_title_is_saved_set_and_restored_without_transcript_text(title_stream):
    with console_module.terminal_title():
        assert title_stream.getvalue() == "\x1b[22;0t\x1b]0;Austere\x07"
    assert title_stream.getvalue() == "\x1b[22;0t\x1b]0;Austere\x07\x1b[23;0t"


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
def test_title_restores_after_exception_or_cancellation(title_stream, failure):
    with pytest.raises(failure), console_module.terminal_title():
        raise failure()
    assert title_stream.getvalue().endswith("\x1b[23;0t")


@pytest.mark.parametrize("terminal", ["dumb", "unknown"])
def test_title_skips_dumb_terminals(title_stream, monkeypatch, terminal):
    monkeypatch.setenv("TERM", terminal)
    with console_module.terminal_title():
        pass
    assert title_stream.getvalue() == ""


def test_title_skips_redirected_output_even_when_terminal_rendering_is_forced(recording_console):
    stream = StringIO()
    console_module.set_console(console_module.create_console(file=stream, force_terminal=True))
    with console_module.terminal_title():
        pass
    assert stream.getvalue() == ""


def test_title_skips_legacy_windows_console(title_stream):
    console_module.set_console(
        console_module.create_console(file=title_stream, force_terminal=True, legacy_windows=True)
    )
    with console_module.terminal_title():
        pass
    assert title_stream.getvalue() == ""


def test_title_restores_if_setting_title_fails(title_stream, monkeypatch):
    def fail(_title):
        raise OSError("output unavailable")

    monkeypatch.setattr(console_module.get_console(), "set_window_title", fail)
    with console_module.terminal_title():
        pass
    assert title_stream.getvalue() == "\x1b[22;0t\x1b[23;0t"


def test_title_io_failure_does_not_mask_session_exception(title_stream, monkeypatch):
    def fail(_text):
        raise OSError("output closed")

    with pytest.raises(RuntimeError, match="session failure"):
        with console_module.terminal_title():
            monkeypatch.setattr(title_stream, "write", fail)
            raise RuntimeError("session failure")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", [None, "start", "body", "stop", "cancel"])
async def test_interactive_session_restores_terminal_and_output(title_stream, monkeypatch, failure_at):
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    lifecycle = []

    @contextmanager
    def output_route(store, *, details_in_file):
        assert store is console_module.get_console().transcript
        assert details_in_file is False  # no log file was configured
        assert title_stream.getvalue().endswith("\x1b]0;Austere\x07")
        lifecycle.append("patch")
        try:
            yield
        finally:
            assert "\x1b[23;0t" not in title_stream.getvalue()
            lifecycle.append("unpatch")

    class Controller:
        def __init__(self, **kwargs):
            pass

        def invalidate(self):
            pass

        def start(self):
            lifecycle.append("start")
            if failure_at == "start":
                raise RuntimeError("start")

        async def stop(self):
            lifecycle.append("stop")
            if failure_at == "stop":
                raise RuntimeError("stop")

    monkeypatch.setattr(session_module, "routed_output", output_route)
    monkeypatch.setattr(session_module, "ReplInputController", Controller)
    frontend = TerminalAdapter(PolicySet())
    monkeypatch.setattr(frontend, "_end_turn", lambda: None)
    monkeypatch.setattr(frontend, "_stop_live_ticker", lambda: None)

    async def run():
        async with frontend.interactive_session():
            lifecycle.append("body")
            if failure_at == "body":
                raise RuntimeError("body")
            if failure_at == "cancel":
                raise asyncio.CancelledError()

    if failure_at:
        expected = asyncio.CancelledError if failure_at == "cancel" else RuntimeError
        with pytest.raises(expected):
            await run()
    else:
        await run()
        assert frontend._controller is None
        assert lifecycle == ["patch", "start", "body", "stop", "unpatch"]
    assert lifecycle[-1] == "unpatch"
    assert frontend._controller is None
    assert not frontend.presentation.active
    assert console_module.get_console().transcript is None
    assert title_stream.getvalue().endswith("\x1b[23;0t")


@pytest.mark.asyncio
async def test_noninteractive_session_never_sets_title(title_stream, monkeypatch):
    monkeypatch.setattr(session_module.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    async with TerminalAdapter(PolicySet()).interactive_session():
        assert title_stream.getvalue() == ""
    assert title_stream.getvalue() == ""

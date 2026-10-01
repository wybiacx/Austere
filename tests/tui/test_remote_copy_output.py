from types import SimpleNamespace

import pytest

from austere.tui.controls import input_app as module
from tests.helpers.tui_input_app import _controller


@pytest.mark.parametrize(
    ("closed", "running", "done", "tty", "term", "result"),
    [
        (False, True, False, True, "xterm", "sent"),
        (True, True, False, True, "xterm", "cancelled"),
        (False, False, False, True, "xterm", "cancelled"),
        (False, True, True, True, "xterm", "cancelled"),
        (False, True, False, False, "xterm", "remote_unavailable"),
        (False, True, False, True, "dumb", "remote_unavailable"),
    ],
)
def test_raw_output_requires_live_app_and_terminal(monkeypatch, closed, running, done, tty, term, result):
    controller = _controller()
    calls = []
    output = SimpleNamespace(
        fileno=lambda: 123,
        write_raw=lambda data: calls.append(("raw", data)),
        flush=lambda: calls.append(("flush",)),
    )
    controller._app = SimpleNamespace(is_running=running, is_done=done, output=output)
    controller._closed = closed
    monkeypatch.setenv("TERM", term)
    monkeypatch.setattr(module.os, "isatty", lambda fd: tty and fd == 123)
    assert controller._send_remote_copy("\x1b]52;c;dGVzdA==\x07") == result
    assert calls == ([("raw", "\x1b]52;c;dGVzdA==\x07"), ("flush",)] if result == "sent" else [])


@pytest.mark.parametrize("error", [OSError(), ValueError(), NotImplementedError()])
def test_output_without_usable_fileno_does_not_send(monkeypatch, error):
    controller = _controller()

    def fileno():
        raise error

    controller._app = SimpleNamespace(
        is_running=True,
        is_done=False,
        output=SimpleNamespace(fileno=fileno, write_raw=lambda data: pytest.fail("unexpected write")),
    )
    monkeypatch.setenv("TERM", "xterm")
    assert controller._send_remote_copy("unused") == "remote_unavailable"

"""Negotiation and screen ownership, including real Application teardown."""

import asyncio

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.application.current import set_app
from prompt_toolkit.application.run_in_terminal import in_terminal
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from austere.tui.controls.input_app import ReplInputController
from austere.tui.controls.input_terminal import POP, PUSH, QUERY, KeyboardProtocol


class Output(DummyOutput):
    def __init__(self):
        self.writes = []
        self.entered = asyncio.Event()

    def write_raw(self, data):
        self.writes.append(data)

    def enter_alternate_screen(self):
        self.writes.append("enter")
        self.entered.set()

    def quit_alternate_screen(self):
        self.writes.append("leave")


@pytest.mark.asyncio
@pytest.mark.parametrize("original", [0, 1, 31])
async def test_query_barrier_push_confirmation_and_owned_restore(original):
    output = Output()
    protocol = KeyboardProtocol(output)
    protocol.enter()
    protocol.enter()
    assert output.writes == [QUERY]
    protocol.response("u", original)
    assert not protocol.pushed
    protocol.response("c", None)
    assert output.writes == [QUERY, PUSH + QUERY]
    protocol.response("u", 1)
    protocol.response("c", None)
    assert protocol.phase == "active" and protocol.timer is None
    protocol.response("u", 31)
    protocol.response("c", None)
    protocol.leave()
    protocol.leave()
    assert output.writes == [QUERY, PUSH + QUERY, POP]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["unsupported", "silent", "unconfirmed", "wrong_flags"])
async def test_fallback_and_late_responses(failure):
    output = Output()
    protocol = KeyboardProtocol(output)
    protocol.enter()
    if failure == "unsupported":
        protocol.response("c", None)
    elif failure in ("unconfirmed", "wrong_flags"):
        protocol.response("u", 0)
        protocol.response("c", None)
        if failure == "wrong_flags":
            protocol.response("u", 0)
            protocol.response("c", None)
    protocol._timeout(protocol.generation)
    assert protocol.phase == "fallback"
    before = output.writes.copy()
    protocol.response("u", 1)
    protocol.response("c", None)
    protocol.leave()
    assert output.writes == before
    assert output.writes.count(POP) == int(failure in ("unconfirmed", "wrong_flags"))


@pytest.mark.asyncio
async def test_old_timer_cannot_change_new_screen():
    output = Output()
    protocol = KeyboardProtocol(output)
    protocol.enter()
    old = protocol.generation
    protocol.leave()
    protocol.enter()
    protocol._timeout(old)
    assert protocol.phase == "probe"
    protocol.leave()


async def _until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.005)


async def _negotiate(pipe, output, previous_pushes=0):
    pipe.send_text("\x1b[?0u\x1b[?62;4c")
    await _until(lambda: output.writes.count(PUSH + QUERY) > previous_pushes)
    pipe.send_text("\x1b[?1u\x1b[?62;4c")
    await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["normal", "cancel", "exception"])
async def test_application_pause_resume_and_exit_order(monkeypatch, ending):
    monkeypatch.setattr("austere.tui.controls.input_terminal._can_negotiate", lambda app: True)
    output = Output()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = ReplInputController(
            status_row=lambda: [], exec_region=lambda: [], cycle_approval_mode=lambda: None
        )
        parser_before = vars(pipe.vt100_parser).copy()
        controller.start()
        try:
            await output.entered.wait()
            await _negotiate(pipe, output)
            # Render/invalidate cannot push additional keyboard stack entries.
            controller.invalidate()
            await asyncio.sleep(0.01)
            with set_app(controller._app):
                async with in_terminal():
                    assert output.writes[-2:] == [POP, "leave"]
            await _negotiate(pipe, output, previous_pushes=1)
            pipe.send_text("a\x1b[13;2ub\x1b[106;5uc\r")
            submission = await asyncio.wait_for(controller.next_submission(), 2)
            assert submission.text == "a\nb\nc"
            if ending == "cancel":
                controller._loop_task.cancel()
            elif ending == "exception":
                controller._app.exit(exception=RuntimeError("test failure"))
        finally:
            await controller.stop()
        assert output.writes == ["enter", QUERY, PUSH + QUERY, POP, "leave"] * 2
        assert set(vars(pipe.vt100_parser)) == set(parser_before)
        assert "enter_alternate_screen" not in vars(output)
        assert "quit_alternate_screen" not in vars(output)


@pytest.mark.asyncio
async def test_first_render_failure_releases_alternate_screen(monkeypatch):
    monkeypatch.setattr("austere.tui.controls.input_terminal._can_negotiate", lambda app: True)
    output = Output()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):

        def fail():
            raise RuntimeError("first render")

        controller = ReplInputController(status_row=fail, exec_region=lambda: [], cycle_approval_mode=lambda: None)
        controller.start()
        await asyncio.wait_for(controller._loop_task, 2)
        await controller.stop()
    assert output.writes == ["enter", QUERY, "leave"]


@pytest.mark.asyncio
async def test_probe_does_not_delay_ordinary_submission(monkeypatch):
    monkeypatch.setattr("austere.tui.controls.input_terminal._can_negotiate", lambda app: True)
    output = Output()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = ReplInputController(
            status_row=lambda: [], exec_region=lambda: [], cycle_approval_mode=lambda: None
        )
        controller.start()
        try:
            await output.entered.wait()
            pipe.send_text("hello\r")
            submission = await asyncio.wait_for(controller.next_submission(), 0.2)
            assert submission.text == "hello"
            await asyncio.sleep(0.26)
            pipe.send_text("\x1b[?0u\x1b[?62;4cafter\r")
            assert (await asyncio.wait_for(controller.next_submission(), 1)).text == "after"
        finally:
            await controller.stop()
    assert output.writes == ["enter", QUERY, "leave"]


@pytest.mark.asyncio
async def test_cleanup_after_output_failure_does_not_pop_twice():
    output = Output()
    protocol = KeyboardProtocol(output)
    protocol.enter()
    protocol.response("u", 0)
    original_flush = output.flush

    def fail_after_push():
        if output.writes[-1].startswith(PUSH):
            raise OSError("test terminal failure")
        original_flush()

    output.flush = fail_after_push
    with pytest.raises(OSError):
        protocol.response("c", None)
    protocol.leave()
    protocol.leave()
    assert output.writes == [QUERY, PUSH + QUERY, POP]
    assert protocol.timer is None


@pytest.mark.parametrize("tty,term", [(False, "xterm-256color"), (True, "dumb")])
@pytest.mark.asyncio
async def test_non_tty_or_dumb_never_negotiates(monkeypatch, tty, term):
    monkeypatch.setenv("TERM", term)
    monkeypatch.setattr("austere.tui.controls.input_terminal.os.isatty", lambda fd: tty)
    output = Output()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = ReplInputController(
            status_row=lambda: [], exec_region=lambda: [], cycle_approval_mode=lambda: None
        )
        controller.start()
        try:
            await output.entered.wait()
            pipe.send_text("ok\r")
            assert (await asyncio.wait_for(controller.next_submission(), 1)).text == "ok"
        finally:
            await controller.stop()
    assert output.writes == ["enter", "leave"]


@pytest.mark.asyncio
async def test_failed_push_write_does_not_pop_preexisting_state():
    output = Output()
    protocol = KeyboardProtocol(output)
    protocol.enter()
    protocol.response("u", 31)

    def fail(data):
        raise OSError("output buffer unavailable")

    output.write_raw = fail
    with pytest.raises(OSError):
        protocol.response("c", None)
    protocol.leave()
    assert output.writes == [QUERY]
    assert not protocol.pushed

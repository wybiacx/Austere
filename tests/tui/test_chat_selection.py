import asyncio
from contextlib import asynccontextmanager

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from austere.tui.controls import chat_copy as copy_module
from austere.tui.controls.input_app import ReplInputController
from austere.tui.controls.select import build_select_panel
from austere.tui.controls.style import PROMPT_STYLE
from austere.tui.theme import PALETTE
from tests.helpers.tui_snapshot.harness import SizedDummyOutput


@pytest.fixture(autouse=True)
def _local_environment(monkeypatch):
    for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "TMUX", "STY", "AUSTERE_OSC52"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def _mouse(code, x, y, release=False):
    return f"\x1b[<{code};{x};{y}{'m' if release else 'M'}"


@asynccontextmanager
async def _running(count=100, *, following=False):
    output = SizedDummyOutput(40, 12)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        controller = ReplInputController(
            status_row=lambda: [], exec_region=lambda: [], cycle_approval_mode=lambda: None
        )
        for i in range(count):
            controller.transcript.append((f"line {i}",), {})
        if not following:
            controller.viewport.home()
        controller.set_draft("draft")
        rendered = asyncio.Event()
        controller._app.after_render += lambda app: rendered.set()
        controller.start()
        await asyncio.wait_for(rendered.wait(), 2)
        try:
            yield controller, pipe, output
        finally:
            await controller.stop()
            assert controller.chat_selection._timer is None
            assert not controller.chat_selection.active


async def _send(controller, pipe, data):
    handled = asyncio.Event()

    def callback(processor):
        handled.set()

    controller._app.key_processor.after_key_press += callback
    try:
        pipe.send_text(data)
        await asyncio.wait_for(handled.wait(), 2)
    finally:
        controller._app.key_processor.after_key_press -= callback


def _dispatch(controller, kind, x, y):
    app = controller._app
    with set_app(app):
        event = MouseEvent(Point(x, y), kind, MouseButton.LEFT, frozenset())
        app.renderer.mouse_handlers.mouse_handlers[y][x](event)


@pytest.mark.asyncio
@pytest.mark.parametrize(("following", "change"), [(True, "append"), (True, "update"), (False, "update")])
async def test_selection_uses_last_painted_frame_before_redraw(following, change):
    async with _running(20, following=following) as (controller, _pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        screen = controller._app.renderer._last_screen
        shown = "".join(screen.data_buffer[0][x].char for x in range(40)).rstrip()
        if change == "append":
            controller.transcript.append(("line 20",), {})
        else:
            controller.transcript.update(13 if following else 0, ("CHANGED",), {})
        # No await or render: all three events hit the already-painted frame.
        _dispatch(controller, MouseEventType.MOUSE_DOWN, 0, 0)
        _dispatch(controller, MouseEventType.MOUSE_MOVE, len(shown), 0)
        _dispatch(controller, MouseEventType.MOUSE_UP, len(shown), 0)
        assert len(copied) == 1
        assert await copied[0].text() == shown


@pytest.mark.asyncio
async def test_speculative_layout_does_not_replace_the_displayed_revision():
    async with _running(20, following=True) as (controller, _pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        frame = controller.chat_selection.frame
        controller.transcript.update(13, ("CHANGED",), {})
        controller.chat_selection.create_content(40, frame.height)
        _dispatch(controller, MouseEventType.MOUSE_DOWN, 0, 0)
        _dispatch(controller, MouseEventType.MOUSE_UP, 7, 0)
        assert await copied[0].text() == "line 13"


@pytest.mark.asyncio
async def test_no_selection_before_first_painted_frame_or_after_invalidation():
    async with _running() as (controller, _pipe, _output):
        chat = controller.chat_selection
        chat.close()
        chat.begin()
        assert not chat.active
        controller._app._redraw()
        controller.transcript.clear()
        controller.transcript.append(("new history",), {})
        chat.begin()
        assert not chat.active


@pytest.mark.asyncio
async def test_release_does_not_copy_unpainted_scroll_destination():
    async with _running() as (controller, _pipe, _output):
        chat = controller.chat_selection
        copied = []
        chat.on_copy = copied.append
        bottom = chat.window.bounds.height - 1
        _dispatch(controller, MouseEventType.MOUSE_DOWN, 0, 1)
        _dispatch(controller, MouseEventType.MOUSE_MOVE, 5, bottom)
        expected = chat.selection.selected_range()
        chat._stop_timer()
        chat._tick()
        _dispatch(controller, MouseEventType.MOUSE_UP, 5, bottom)
        assert await copied[0].text() == await expected.text()


@pytest.mark.asyncio
async def test_sgr_batch_selects_and_releases_without_intermediate_render():
    async with _running() as (controller, pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 4, 2) + _mouse(0, 4, 2, True))
        assert len(copied) == 1
        assert await copied[0].text() == "line 0\nlin"
        assert not controller.chat_selection.active
        assert controller._app.layout.current_buffer is controller._buffer
        assert controller._buffer.text == "draft"
        assert not controller._pending


@pytest.mark.asyncio
async def test_release_automatically_writes_selected_text_and_shows_status(monkeypatch):
    written = []
    monkeypatch.setattr(copy_module, "write_clipboard", lambda text: written.append(text) or "ok")
    async with _running() as (controller, pipe, _output):
        await _send(controller, pipe, _mouse(0, 2, 1) + _mouse(32, 5, 2) + _mouse(0, 5, 2, True))
        worker = controller.chat_copy._worker
        if worker is not None:
            await asyncio.wait_for(worker, 2)
        assert written == ["ine 0\nline"]
        assert controller.chat_copy.hint == "copied"
        assert "copied" in str(controller._status_fragments())
        assert len(controller.transcript.blocks) == 100


@pytest.mark.asyncio
async def test_ssh_release_sends_selected_text_to_app_output(monkeypatch):
    from austere.tui.controls import input_app as input_module

    monkeypatch.setenv("SSH_TTY", "test")
    monkeypatch.setattr(copy_module, "write_clipboard", lambda text: pytest.fail("server clipboard write"))
    async with _running() as (controller, pipe, output):
        calls = []
        original_isatty = input_module.os.isatty
        monkeypatch.setattr(input_module.os, "isatty", lambda fd: fd == 12345 or original_isatty(fd))
        monkeypatch.setattr(output, "fileno", lambda: 12345)
        monkeypatch.setattr(output, "write_raw", lambda sequence: calls.append(("raw", sequence)))
        monkeypatch.setattr(output, "flush", lambda: calls.append(("flush",)))
        await _send(controller, pipe, _mouse(0, 2, 1) + _mouse(32, 5, 2) + _mouse(0, 5, 2, True))
        worker = controller.chat_copy._worker
        if worker is not None:
            await asyncio.wait_for(worker, 2)
        raw = ("raw", "\x1b]52;c;aW5lIDAKbGluZQ==\x07")
        assert [call for call in calls if call[0] == "raw"] == [raw]
        assert calls[calls.index(raw) + 1] == ("flush",)
        assert controller.chat_copy.hint == "copy request sent"
        assert "copy request sent" in str(controller._status_fragments())
        assert controller._buffer.text == "draft"
        assert len(controller.transcript.blocks) == 100
        controller._app.exit()
        assert controller._send_remote_copy("late") == "cancelled"
        assert [call for call in calls if call[0] == "raw"] == [raw]


@pytest.mark.asyncio
async def test_release_over_input_is_captured_by_chat():
    async with _running() as (controller, pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 5, 10) + _mouse(0, 5, 10, True))
        assert len(copied) == 1
        assert (await copied[0].text()).startswith("line 0\nline 1")
        assert controller._buffer.text == "draft"
        assert controller._buffer.selection_state is None


@pytest.mark.asyncio
async def test_edge_timer_extends_selection_across_screens_without_more_mouse_events():
    async with _running() as (controller, pipe, _output):
        chat = controller.chat_selection
        bottom = chat.window.bounds.height
        await _send(controller, pipe, _mouse(0, 1, 2) + _mouse(32, 5, bottom))
        assert chat._timer is not None
        initial = chat.selection.end.block_id
        for _ in range(4):
            # Invoke the registered callback deterministically instead of
            # sleeping through scrolling intervals in the test suite.
            chat._stop_timer()
            chat._tick()
            controller._app._redraw()
        assert chat.selection.end.block_id > initial + bottom
        assert chat._timer is not None
        await _send(controller, pipe, _mouse(32, 5, 3))
        assert chat._timer is None


@pytest.mark.asyncio
async def test_escape_cancels_selection_without_stopping_or_rolling_back():
    async with _running() as (controller, pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 5, 2))
        assert controller.chat_selection.active
        await _send(controller, pipe, "\x1b")
        assert not controller.chat_selection.active
        assert not controller.stop_event.is_set()
        assert not controller._pending
        assert copied == []


@pytest.mark.asyncio
async def test_modal_and_destructive_history_change_cancel_selection():
    async with _running() as (controller, pipe, _output):
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 5, 2))
        controller.transcript.clear()
        assert not controller.chat_selection.active
        controller.transcript.append(("restored",), {})
        controller._app._redraw()
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 4, 1))
        modal = asyncio.create_task(controller.show_modal(build_select_panel("choose", [("a", "A")])))
        await asyncio.sleep(0)
        assert not controller.chat_selection.active
        modal.cancel()
        with pytest.raises(asyncio.CancelledError):
            await modal


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("presentation", "preview_lines"), [("docked", 100), ("fullscreen", 100), ("auto", 100), ("auto", 3)]
)
async def test_modal_mouse_routing_blocks_chat_drag_and_preserves_preview_scroll(presentation, preview_lines):
    async with _running() as (controller, pipe, _output):
        panel = build_select_panel(
            "",
            [("approve", "Approve"), ("deny", "Deny")],
            header="\n".join(f"preview {i}" for i in range(preview_lines)),
            presentation=presentation,
        )
        modal = asyncio.create_task(controller.show_modal(panel))
        await asyncio.sleep(0)
        try:
            controller._app._redraw()
            preview_window = panel.container.children[0]
            preview = preview_window.content
            screen = controller._app.renderer._last_screen
            preview_y = screen.visible_windows_to_write_positions[preview_window].ypos
            if presentation == "docked" or preview_lines == 3:
                _dispatch(controller, MouseEventType.MOUSE_DOWN, 0, 0)
                assert not controller.chat_selection.active
                anchor = controller.viewport.anchor
                _dispatch(controller, MouseEventType.SCROLL_DOWN, 0, 0)
                assert controller.viewport.anchor != anchor
                assert preview.offset == 0
            else:
                assert controller.chat_selection.frame is None
            anchor = controller.viewport.anchor
            _dispatch(controller, MouseEventType.SCROLL_DOWN, 0, preview_y)
            assert preview.offset == (3 if preview_lines == 100 else 0)
            assert controller.viewport.anchor == anchor
            assert controller._app.layout.current_control is panel.focus
            assert controller._buffer.text == "draft"
            assert not controller._pending
            await _send(controller, pipe, "\x1b")
            assert await modal is None
            controller._app._redraw()
            _dispatch(controller, MouseEventType.MOUSE_DOWN, 0, 0)
            assert controller.chat_selection.active
        finally:
            if not modal.done():
                modal.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await modal


@pytest.mark.asyncio
async def test_resize_cancels_but_stream_updates_do_not():
    async with _running() as (controller, pipe, output):
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 4, 2))
        controller.transcript.append(("new",), {})
        controller._app._redraw()
        assert controller.chat_selection.active
        output._size = output._size._replace(columns=30)
        controller._app._redraw()
        assert not controller.chat_selection.active


@pytest.mark.asyncio
async def test_legacy_release_with_unknown_button_ends_drag():
    async with _running() as (controller, pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        release = "\x1b[M" + chr(35) + chr(36) + chr(34)
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 4, 2) + release)
        assert len(copied) == 1
        assert await copied[0].text() == "line 0\nlin"
        assert not controller.chat_selection.active


@pytest.mark.asyncio
async def test_selected_cells_have_the_theme_background_and_clear_on_submit():
    async with _running() as (controller, pipe, _output):
        await _send(controller, pipe, _mouse(0, 2, 1) + _mouse(32, 4, 1))
        controller._app._redraw()
        screen = controller._app.renderer._last_screen
        for x in (1, 2):
            style = screen.data_buffer[0][x].style
            assert "class:chat.selection" in style
            assert PROMPT_STYLE.get_attrs_for_style_str(style).bgcolor == PALETTE["highlight_bg"].lstrip("#")
        assert "class:chat.selection" not in screen.data_buffer[0][0].style
        await _send(controller, pipe, "\r")
        assert not controller.chat_selection.active
        assert controller.viewport.following
        assert controller._pending[0].text == "draft"


@pytest.mark.asyncio
async def test_scrolling_stops_at_history_boundary():
    async with _running(2) as (controller, pipe, _output):
        chat = controller.chat_selection
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 5, chat.window.bounds.height))
        chat._stop_timer()
        chat._tick()
        assert chat._timer is None


@pytest.mark.asyncio
async def test_single_click_and_external_release_do_not_copy():
    async with _running() as (controller, pipe, _output):
        copied = []
        controller.chat_selection.on_copy = copied.append
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(0, 1, 1, True))
        assert not copied
        await _send(controller, pipe, _mouse(0, 1, 1) + _mouse(32, 4, 2) + _mouse(35, 4, 2))
        assert not controller.chat_selection.active
        assert not copied

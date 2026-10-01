import asyncio
import threading

import pytest
from rich.text import Text

from austere.tui.transcript import selection as selection_module
from austere.tui.transcript.copy_map import CopyCancelled
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block
from austere.tui.transcript.selection import Position, SelectedRange, TranscriptSelection, column_at_cell
from austere.tui.transcript.viewport import TranscriptViewport


def _viewport(count=20, height=4):
    store = TranscriptStore()
    for index in range(count):
        store.append((f"line {index}",), {})
    viewport = TranscriptViewport(store)
    viewport.layout(30, height).commit()
    return viewport


@pytest.mark.asyncio
async def test_selection_copies_the_displayed_detail_mode_only():
    store = TranscriptStore()
    block_id = store.append(("short",), {}, details=("complete output",))
    short = SelectedRange(store.snapshot(), 80, Position(block_id, 0, 0), Position(block_id, 0, 99))
    store.set_expanded(True)
    full = SelectedRange(store.snapshot(), 80, Position(block_id, 0, 0), Position(block_id, 0, 99))
    assert await short.text() == "short"
    assert await full.text() == "complete output"


@pytest.mark.asyncio
async def test_selection_after_modal_close_copies_only_last_painted_prefix():
    store = TranscriptStore()
    store.append(("first",), {})
    store.append(("second",), {})
    store.set_tail("status", ("working",))
    store.set_tail("tasks", ("todo",))
    modal = True
    viewport = TranscriptViewport(store, visible_count=lambda: store.body_count if modal else len(store.blocks))
    assert viewport.layout(80, 10).commit()
    modal = False
    selection = TranscriptSelection(viewport, 0, 0)
    selection.viewport.scroll(100)
    frame = selection.viewport.layout(80, 10)
    selection.present(frame)
    selection.move(99, 99)
    assert await selection.selected_range().text() == "first\nsecond"
    assert viewport.layout(80, 10).commit()
    selection = TranscriptSelection(viewport, 0, 0)
    selection.move(99, 99)
    assert await selection.selected_range().text() == "first\nsecond\nworking\ntodo"


@pytest.mark.asyncio
async def test_extraction_runs_rendering_outside_event_loop(monkeypatch):
    ui_thread = threading.get_ident()
    original = selection_module.render_copy_layout

    def render(*args, **kwargs):
        assert threading.get_ident() != ui_thread
        return original(*args, **kwargs)

    monkeypatch.setattr(selection_module, "render_copy_layout", render)
    viewport = _viewport(2)
    selection = TranscriptSelection(viewport, 0, 0)
    selection.move(4, 0)
    assert await selection.selected_range().text() == "line"


@pytest.mark.asyncio
async def test_ui_stays_responsive_while_private_renderer_is_busy():
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    ui_thread = threading.get_ident()

    class MutableRenderable:
        def __init__(self):
            self.count = 0

        def __rich_console__(self, console, options):
            self.count += 1
            if threading.get_ident() != ui_thread:
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(2)
            yield Text(f"call {self.count}")

    store = TranscriptStore()
    block_id = store.append((MutableRenderable(),), {})
    chosen = SelectedRange(store.snapshot(), 80, Position(block_id, 0, 0), Position(block_id, 0, 6))
    task = asyncio.create_task(chosen.text())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        responsive = asyncio.Event()
        loop.call_soon(responsive.set)
        await asyncio.wait_for(responsive.wait(), 1)
        assert not task.done()
        # The foreground and background renders must not share mutable state.
        visible = render_block(store.blocks[0], 80)
        assert "".join(text for _style, text in visible[0]) == "call 1"
        release.set()
        assert await asyncio.wait_for(task, 2) == "call 1"
        assert store.blocks[0].objects[0].count == 0
    finally:
        release.set()
        await task


@pytest.mark.asyncio
async def test_cancellation_joins_the_actual_extraction_worker(monkeypatch):
    entered = asyncio.Event()
    finished = threading.Event()
    loop = asyncio.get_running_loop()

    def render(block, width, *, cancel, page_sources=None):
        loop.call_soon_threadsafe(entered.set)
        try:
            assert cancel.wait(2)
            raise CopyCancelled
        finally:
            finished.set()

    monkeypatch.setattr(selection_module, "render_copy_layout", render)
    viewport = _viewport(2)
    selection = TranscriptSelection(viewport, 0, 0)
    selection.move(4, 0)
    task = asyncio.create_task(selection.selected_range().text())
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert finished.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_cross_screen_range_uses_history_positions(reverse):
    viewport = _viewport()
    viewport.home()
    viewport.layout(30, 4).commit()
    selection = TranscriptSelection(viewport, 0, 0)
    selection.viewport.scroll(10)
    frame = selection.viewport.layout(30, 4)
    frame.commit()
    selection.present(frame)
    selection.move(7, 3)
    if reverse:
        selection.start, selection.end = selection.end, selection.start
    chosen = selection.selected_range()
    assert chosen is not None
    assert await chosen.text() == "\n".join(f"line {i}" for i in range(14))
    selection.restore()
    assert not viewport.following
    assert viewport.anchor == selection.viewport.anchor


@pytest.mark.asyncio
async def test_live_updates_do_not_change_pinned_selection():
    viewport = _viewport(2)
    selection = TranscriptSelection(viewport, 0, 0)
    selection.move(6, 1)
    viewport.store.update(viewport.store.blocks[-1].id, ("changed",), {})
    viewport.store.append(("new",), {})
    assert selection.valid
    assert await selection.selected_range().text() == "line 0\nline 1"
    assert selection.viewport.store.blocks[0] is viewport.store.blocks[0]


@pytest.mark.parametrize("operation", ["clear", "replace", "remove", "remove_from"])
def test_destructive_changes_invalidate_selection(operation):
    viewport = _viewport()
    selection = TranscriptSelection(viewport, 0, 0)
    selection.move(5, 1)
    store = viewport.store
    if operation == "replace":
        store.replace(TranscriptStore())
    elif operation == "remove":
        store.remove({store.blocks[-1].id})
    elif operation == "remove_from":
        store.remove_from(store.blocks[-1].id)
    else:
        store.clear()
    assert not selection.valid
    assert selection.selected_range() is None


def test_click_and_zero_length_selection_do_not_copy_or_change_following():
    viewport = _viewport()
    selection = TranscriptSelection(viewport, 0, 0)
    assert selection.selected_range() is None
    selection.move(3, 0)
    selection.move(0, 0)
    assert selection.selected_range() is None
    click = TranscriptSelection(viewport, 0, 0)
    click.restore()
    assert viewport.following


def test_highlighting_never_changes_cached_rows():
    viewport = _viewport()
    original = viewport.visible(30, 4)
    selection = TranscriptSelection(viewport, 1, 0)
    selection.move(3, 0)
    rows = selection.rows(30, 4)
    assert "class:chat.selection" in rows[0][1][0]
    assert "class:chat.selection" not in rows[0][0][0]
    assert "class:chat.selection" not in rows[0][3][0]
    assert viewport.visible(30, 4) == original


@pytest.mark.parametrize(
    ("text", "cell", "column"), [("中文", 1, 1), ("中文", 2, 1), ("e\u0301x", 1, 2), ("👩‍👧x", 2, 3)]
)
def test_hit_testing_snaps_complete_character_clusters(text, cell, column):
    assert column_at_cell(text, cell) == column


def test_selection_over_large_history_keeps_rendering_lazy():
    viewport = _viewport(10_000)
    calls = []
    render = viewport.render

    def counted(block, width):
        calls.append(block.id)
        return render(block, width)

    viewport.render = counted
    selection = TranscriptSelection(viewport, 0, 0)
    for _ in range(20):
        selection.move(3, 1)
        selection.rows(30, 4)
    assert not calls
    selection.viewport.scroll(-3)
    selection.rows(30, 4)
    assert len(calls) == 3

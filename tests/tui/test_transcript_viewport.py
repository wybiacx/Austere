import pytest
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.utils import get_cwidth

from austere.tui.controls.transcript import TranscriptControl
from austere.tui.transcript.detail_layout import DetailLayout, DetailRows
from austere.tui.transcript.model import TranscriptBlock, TranscriptStore
from austere.tui.transcript.viewport import TranscriptViewport
from tests.helpers.tui_input_app import _controller, _press
from tests.helpers.tui_snapshot.harness import SizedDummyOutput, render_app_grid


def _store(count=100):
    store = TranscriptStore()
    for index in range(count):
        store.append((f"line {index}",), {})
    return store


def _lines(viewport, width=80, height=10):
    return ["".join(text for _style, text in row) for row in viewport.visible(width, height)]


def test_bottom_follow_and_detached_history():
    store = _store()
    viewport = TranscriptViewport(store)
    assert _lines(viewport) == [f"line {index}" for index in range(90, 100)]
    viewport.scroll(-9)
    before = _lines(viewport)
    store.append(("new",), {})
    assert _lines(viewport) == before
    assert viewport.unread
    viewport.end()
    assert _lines(viewport)[-1] == "new"
    assert not viewport.unread


def test_detail_toggle_reuses_identity_and_does_not_mark_content_unread():
    store = _store()
    target = store.append(("summary",), {}, details=("detail line 1\ndetail line 2",))
    viewport = TranscriptViewport(store)
    _lines(viewport)
    viewport.scroll(-1)
    anchor = viewport.anchor
    store.set_expanded(True)
    _lines(viewport)
    assert viewport.anchor[0] == anchor[0]
    assert not viewport.following
    assert not viewport.unread
    viewport.end()
    assert _lines(viewport)[-2:] == ["detail line 1", "detail line 2"]
    assert store.blocks[-1].id == target
    store.set_expanded(False)
    assert _lines(viewport)[-1] == "summary"


def test_prepared_details_remain_lazy_across_viewport_cache_hits():
    store = TranscriptStore()
    block_id = store.append(("summary",), {})
    pages = tuple(TranscriptBlock(index, 0, (f"detail {index}",), {}) for index in range(12))
    store.publish_details(block_id, ("details",), DetailLayout(80, pages, tuple(range(1, 13))))
    viewport = TranscriptViewport(store)
    store.set_expanded(True)

    rows = viewport._rows(0)
    assert isinstance(rows, DetailRows)
    assert len(rows) == 12
    assert viewport._rows(0) is rows
    assert not rows.cache
    assert _lines(viewport, height=2) == ["detail 10", "detail 11"]
    assert viewport.layout(80, 2).rows == [rows[10], rows[11]]
    assert set(rows.cache) == {10, 11}

    store.set_expanded(False)
    assert _lines(viewport, height=2) == ["summary"]
    store.set_expanded(True)
    assert _lines(viewport, height=2) == ["detail 10", "detail 11"]
    assert viewport._rows(0) is rows
    assert set(rows.cache) == {10, 11}


def test_status_animation_does_not_create_unread_content():
    store = _store()
    status = store.set_tail("status", ("frame 1",), {})
    viewport = TranscriptViewport(store)
    _lines(viewport)
    viewport.scroll(-1)
    store.update(status, ("frame 2",), {}, content=False)
    assert not viewport.unread
    store.append(("real output",), {})
    assert viewport.unread


def test_scroll_edges_clamp_and_down_to_bottom_resumes_follow():
    viewport = TranscriptViewport(_store())
    _lines(viewport)
    viewport.scroll(-1000)
    assert _lines(viewport)[0] == "line 0"
    viewport.scroll(1000)
    assert viewport.following
    assert _lines(viewport)[-1] == "line 99"


def test_resize_retains_block_anchor():
    store = TranscriptStore()
    for index in range(100):
        store.append((f"message {index} " + "text " * 20,), {})
    viewport = TranscriptViewport(store)
    _lines(viewport)
    viewport.scroll(-15)
    _lines(viewport)
    anchor_id = viewport.anchor[0]
    _lines(viewport, width=30)
    assert viewport.anchor[0] == anchor_id
    assert not viewport.following


def test_large_history_does_not_render_outside_viewport_on_tick_or_update():
    calls = []

    def render(block, width):
        calls.append((block.id, block.version, width))
        return [[("", str(block.objects[0]))]]

    store = _store(10_000)
    viewport = TranscriptViewport(store, render)
    _lines(viewport)
    assert len(calls) == 10
    for _ in range(20):
        _lines(viewport)
    assert len(calls) == 10
    store.update(store.blocks[-1].id, ("delta",), {})
    _lines(viewport)
    assert len(calls) == 11
    viewport.home()
    assert _lines(viewport)[0] == "line 0"
    assert len(calls) == 21


def test_display_revision_retains_only_changed_versions_until_selection():
    class Blocks(list):
        slices = 0
        walks = 0

        def __getitem__(self, key):
            if isinstance(key, slice):
                self.slices += 1
            return super().__getitem__(key)

        def __iter__(self):
            self.walks += 1
            return super().__iter__()

    store = _store(10_000)
    store.blocks = Blocks(store.blocks)
    viewport = TranscriptViewport(store)
    for _ in range(20):
        assert viewport.layout(80, 10).commit()
    assert store.blocks.slices == store.blocks.walks == 0
    pin = viewport.presented.pin
    old = store.blocks[5_000]
    store.update(old.id, ("new version",), {})
    store.update(old.id, ("newest version",), {})
    store.append(("not yet displayed",), {})
    assert pin.previous == {5_000: old}
    snapshot = viewport.snapshot()
    assert len(snapshot.store.blocks) == 10_000
    assert snapshot.store.blocks[5_000] is old
    assert store.blocks.slices == 1
    assert viewport.layout(80, 10).commit()
    assert not pin.valid and pin.previous == {}
    assert viewport.presented.pin.previous == {}


def test_cache_eviction_does_not_discard_history():
    viewport = TranscriptViewport(_store(500))
    _lines(viewport)
    for _ in range(60):
        viewport.scroll(-9)
        _lines(viewport)
    assert len(viewport._cache) <= 256
    viewport.end()
    assert _lines(viewport)[-1] == "line 499"
    viewport.home()
    assert _lines(viewport)[0] == "line 0"
    assert len(viewport.store.blocks) == 500


def test_clear_and_retry_removal_leave_valid_anchor():
    store = _store()
    viewport = TranscriptViewport(store)
    _lines(viewport)
    viewport.scroll(-9)
    store.remove_from(store.blocks[50].id)
    assert _lines(viewport)[-1] == "line 49"
    store.clear()
    assert _lines(viewport) == []


@pytest.mark.parametrize("body_count", [0, 1, 30])
def test_hidden_tail_is_outside_layout_and_navigation_without_mutating_store(body_count):
    store = _store(body_count)
    status = store.set_tail("status", ("working",))
    tasks = store.set_tail("tasks", ("todo",))
    modal = False
    rendered = []

    def render(block, width):
        rendered.append(block.id)
        return [[("", str(block.objects[0]))]]

    viewport = TranscriptViewport(store, render, visible_count=lambda: store.body_count if modal else len(store.blocks))
    assert _lines(viewport)[-2:] == ["working", "todo"]
    versions = store.revision, store.content_revision, store.destructive_revision
    modal = True
    rendered.clear()
    for navigate in (lambda: None, viewport.home, lambda: viewport.scroll(1000), viewport.end):
        navigate()
        lines = _lines(viewport)
        assert "working" not in lines and "todo" not in lines
        assert len(lines) == min(body_count, 10)
    assert status not in rendered and tasks not in rendered
    assert (store.revision, store.content_revision, store.destructive_revision) == versions
    assert not viewport.unread
    store.set_tail("status", ("new frame",), content=False)
    store.set_tail("tasks", ("updated todo",))
    assert _lines(viewport) == [f"line {index}" for index in range(max(0, body_count - 10), body_count)]
    modal = False
    assert _lines(viewport)[-2:] == ["new frame", "updated todo"]
    assert [block.id for block in store.blocks[-2:]] == [status, tasks]


def test_hidden_tail_keeps_detached_anchor_and_modal_scroll_position():
    store = _store()
    store.set_tail("status", ("working",))
    store.set_tail("tasks", ("todo",))
    modal = False
    viewport = TranscriptViewport(store, visible_count=lambda: store.body_count if modal else len(store.blocks))
    _lines(viewport)
    viewport.scroll(-30)
    before = _lines(viewport)
    anchor = viewport.anchor
    modal = True
    assert _lines(viewport) == before
    assert viewport.anchor == anchor and not viewport.following and not viewport.unread
    viewport.scroll(-3)
    before = _lines(viewport, width=60, height=5)
    anchor = viewport.anchor
    modal = False
    assert _lines(viewport, width=60, height=5) == before
    assert viewport.anchor == anchor and not viewport.following and not viewport.unread


def test_hidden_tail_clamps_tail_anchor_and_shows_finished_status_as_history():
    store = _store(2)
    status = store.set_tail("status", ("working",))
    store.set_tail("tasks", ("todo",))
    modal = False
    viewport = TranscriptViewport(store, visible_count=lambda: store.body_count if modal else len(store.blocks))
    viewport.following, viewport.anchor = False, (status, 0)
    modal = True
    assert _lines(viewport, height=1) == ["line 1"]
    store.finish_tail("status", ("finished",), {})
    viewport.end()
    assert _lines(viewport, height=1) == ["finished"]
    store.set_tail("tasks", None)
    modal = False
    assert _lines(viewport, height=1) == ["finished"]


def test_frame_freezes_visible_prefix_across_modal_close():
    store = _store(2)
    store.set_tail("status", ("working",))
    store.set_tail("tasks", ("todo",))
    modal = True
    viewport = TranscriptViewport(store, visible_count=lambda: store.body_count if modal else len(store.blocks))
    frame = viewport.layout(80, 10)
    assert frame.commit()
    modal = False
    frozen = viewport.snapshot(frame)
    frozen.end()
    assert _lines(frozen) == ["line 0", "line 1"]
    assert not frame.commit()
    assert _lines(viewport)[-2:] == ["working", "todo"]


def test_wheel_does_not_claim_clicks_or_input_focus():
    viewport = TranscriptViewport(_store())
    _lines(viewport)
    control = TranscriptControl(viewport)
    event = MouseEvent(Point(0, 0), MouseEventType.SCROLL_UP, MouseButton.NONE, frozenset())
    assert control.mouse_handler(event) is None
    assert not viewport.following
    assert not control.is_focusable()


@pytest.mark.asyncio
async def test_fullscreen_keys_keep_draft_and_grid_reserves_input():
    controller = _controller()
    for index in range(100):
        controller.transcript.append((f"message {index}",), {})
    controller._buffer.text = "draft"
    grid = render_app_grid(controller._app, columns=80, rows=24)
    assert controller._app.full_screen
    assert controller._app.mouse_support()
    assert "message 99" in "\n".join(grid)
    assert "draft" in "\n".join(grid)
    _press(controller, "pageup")
    assert not controller.viewport.following
    assert controller._buffer.text == "draft"
    _press(controller, "c-home")
    assert "message 0" in "\n".join(render_app_grid(controller._app, columns=80, rows=24))
    _press(controller, "c-end")
    assert controller.viewport.following


@pytest.mark.asyncio
@pytest.mark.parametrize("columns", [40, 80, 81])
async def test_unread_hint_is_centered_and_hides_after_returning_to_bottom(columns):
    controller = _controller()
    controller._app.output = SizedDummyOutput(columns, 24)
    for index in range(100):
        controller.transcript.append((f"message {index}",), {})
    render_app_grid(controller._app, columns=columns, rows=24)
    _press(controller, "pageup")
    assert not controller.viewport.unread
    controller.transcript.append(("new message",), {})
    hint = "ctrl+end to bottom ↓"
    grid = render_app_grid(controller._app, columns=columns, rows=24)
    [line] = [line for line in grid if hint in line]
    assert line.strip() == hint
    assert line.index(hint) == (columns - get_cwidth(hint)) // 2
    _press(controller, "c-end")
    grid = render_app_grid(controller._app, columns=columns, rows=24)
    assert hint not in "\n".join(grid)
    assert controller.viewport.following


@pytest.mark.asyncio
@pytest.mark.parametrize("columns,rows", [(80, 24), (40, 8), (20, 4)])
async def test_small_terminal_preserves_editable_input(columns, rows):
    controller = _controller(exec_region=lambda: [("", "tool output\n" * 30)])
    controller._app.output = SizedDummyOutput(columns, rows)
    controller._buffer.text = "draft"
    grid = "\n".join(render_app_grid(controller._app, columns=columns, rows=rows))
    assert "draft" in grid
    assert "Window too small" not in grid


@pytest.mark.asyncio
async def test_clipped_execution_panel_keeps_selected_task_visible():
    fragments = []
    for index in range(30):
        fragments.append(("class:toolbar.cursor" if index == 29 else "", f"task {index}\n"))
    controller = _controller(exec_region=lambda: fragments)
    controller._app.output = SizedDummyOutput(80, 24)
    grid = "\n".join(render_app_grid(controller._app, columns=80, rows=24))
    assert "task 29" in grid

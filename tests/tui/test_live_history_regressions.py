from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
from itertools import islice

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from austere.app.output_details import ToolOutputPage
from austere.core.runtime.event import EventKind
from austere.tui import adapter as adapter_module
from austere.tui.blocks.clamp import ClampedOutput
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.console import OutputMargin
from austere.tui.controls import details as details_module
from austere.tui.controls.details import DetailController
from austere.tui.layout.copying import reverse_text_clusters, text_clusters
from austere.tui.stream import flush_event_stream_v2, on_event_v2, print_tool_renderable, suppress_next_denied_trace
from austere.tui.stream.retained import refresh_retained_tools, update_retained_tool
from austere.tui.stream.state import get_event_stream_state
from austere.tui.tools import ToolRenderContext, get_renderer
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block
from austere.tui.transcript.selection import TranscriptSelection
from austere.tui.transcript.viewport import TranscriptViewport
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin
from tests.helpers.tui_events import _event


def _plain(rows):
    return ["".join(text for _style, text in row) for row in rows]


def _history(store):
    return "\n".join(line for block in store.blocks for line in _plain(render_block(block, 80)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,args",
    [
        ("web_search", {"query": "example"}),
        ("web_fetch", {"url": "https://example.com", "query": "example"}),
    ],
)
async def test_canceled_web_approval_finishes_its_original_block(recording_console, monkeypatch, name, args):
    store = recording_console.transcript = TranscriptStore()

    async def cancel(*_args, **_kwargs):
        return "cancel_to_human"

    monkeypatch.setattr(adapter_module.TerminalAdapter, "_select_prompt", cancel)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, name=name, arguments=args))
    original_id = next(iter(get_event_stream_state().retained_tools))
    on_event_v2(_event(EventKind.POLICY_DECIDED, name=name, arguments=args, decision="require_approval"))
    await _frontend().request_tool_approval(_invocation(name, args))
    on_event_v2(_event(EventKind.TOOL_DENIED, name=name, arguments=args, text="user canceled tool approval"))
    leftover = bool(get_event_stream_state().retained_tools)
    refresh_retained_tools()
    flush_event_stream_v2()
    text = _history(store)
    assert not leftover, text
    assert text.count("canceled") == 1
    assert "interrupted" not in text
    assert "Searching" not in text and "Fetching" not in text
    assert "canceled" in "\n".join(_plain(render_block(store.blocks[store.positions[original_id]], 80)))


def test_suppressed_denial_removes_only_its_unfinished_block(recording_console):
    store = recording_console.transcript = TranscriptStore()
    first, other = {"query": "first"}, {"query": "other"}
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, name="web_search", arguments=first))
    original_id = next(iter(get_event_stream_state().retained_tools))
    on_event_v2(_event(EventKind.TOOL_CALL_STARTED, name="web_search", arguments=other))
    other_id = next(key for key in get_event_stream_state().retained_tools if key != original_id)
    print_tool_renderable(Text("first canceled"))
    suppress_next_denied_trace("web_search", first)
    on_event_v2(_event(EventKind.TOOL_DENIED, name="web_search", arguments=first))
    assert original_id not in store.positions
    assert set(get_event_stream_state().retained_tools) == {other_id}
    assert _history(store).count("first canceled") == 1


@pytest.mark.parametrize("width,character", [(80, "x"), (40, "汉"), (80, "e\u0301")])
def test_running_summary_has_a_visual_line_budget(recording_console, width, character):
    store = recording_console.transcript = TranscriptStore()
    raw = character * 100_000 + "END"
    ctx = ToolRenderContext("bash", arguments={"command": "print data"})
    update_retained_tool(ctx, (raw,), detail_lines=(raw,))
    block = store.blocks[0]
    assert len(render_block(block, width)) <= 9  # Head, command, six body rows, optional notice.
    assert block.details[0].renderable.lines == (raw,)


def test_animation_never_sends_a_whole_long_output_line_to_rich(recording_console, monkeypatch):
    store = recording_console.transcript = TranscriptStore()
    raw = "x" * 200_000
    update_retained_tool(ToolRenderContext("bash"), (raw,), detail_lines=(raw,))
    sizes = []
    original = Console.render_lines

    def measure(self, renderable, *args, **kwargs):
        if isinstance(renderable, Text):
            sizes.append(len(renderable.plain))
        return original(self, renderable, *args, **kwargs)

    monkeypatch.setattr(Console, "render_lines", measure)
    for _ in range(3):
        refresh_retained_tools()
        render_block(store.blocks[0], 80)
    assert max(sizes) <= 4096


@pytest.mark.parametrize("text", ["汉字", "e\u0301f\u0301", "a\U0001f469\U0001f3fd\u200d\U0001f4bbb", "a\u200d"])
def test_reverse_preview_keeps_existing_cluster_boundaries(text):
    assert list(reverse_text_clusters(text)) == list(reversed(list(text_clusters(text))))


def test_leading_joiner_tail_preview_terminates_in_subprocess():
    # Cold imports must not consume the preview's deadlock-detection budget.
    script = (
        "import faulthandler\n"
        "from io import StringIO\n"
        "from austere.tui.layout.copying import reverse_text_clusters\n"
        "from austere.tui.blocks.activity import ToolActivity\n"
        "from austere.tui.console import create_console\n"
        "faulthandler.dump_traceback_later(3, exit=True)\n"
        "try:\n"
        "    text = chr(0x200d) + 'A'\n"
        "    assert sum(1 for _ in reverse_text_clusters(text)) == 2\n"
        "    output = StringIO()\n"
        "    console = create_console(file=output, width=80, force_terminal=False)\n"
        "    console.print(ToolActivity('tool', 0.0, lines=(text,)))\n"
        "    assert 'A' in output.getvalue()\n"
        "finally:\n"
        "    faulthandler.cancel_dump_traceback_later()\n"
        "print('ok')\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30, check=True)
    assert result.stdout == "ok\n"


@pytest.mark.parametrize(
    "text",
    ["", "\u200d", "\u200dA", "\u200dA\u0301", "\u200d汉", "\u200d\u200dA", "\u200dA\u200d", "\u200d\u0301A"],
    ids=["empty", "joiner", "leading", "combining", "wide", "repeated", "both-ends", "leading-extension"],
)
def test_reverse_clusters_have_nonnegative_strictly_decreasing_bounds(text):
    chunks = list(islice(reverse_text_clusters(text), len(text) + 1))
    assert len(chunks) <= len(text)
    end = len(text)
    for start, stop, chunk in chunks:
        assert 0 <= start < stop == end
        assert chunk == text[start:stop]
        end = start
    assert end == 0
    assert "".join(chunk for _, _, chunk in reversed(chunks)) == text


@pytest.mark.parametrize("tail", [False, True])
@pytest.mark.parametrize("text", ["x" + "\u0301" * 10_000, "\u200b" * 10_000], ids=["oversize-cluster", "zero-width"])
def test_oversize_combining_cluster_is_omitted_as_one_unit(recording_console, tail, text):
    body = ClampedOutput((text,), max_lines=2, bounded=True, tail=tail)
    rows = recording_console.render_lines(body, recording_console.options.update(width=20), pad=False)
    assert len(rows) <= 2
    text_shown = "".join(segment.text for row in rows for segment in row)
    assert cell_len(text_shown) <= 40
    assert len(text_shown) <= 40 * 8 + 1
    if text.startswith("x"):
        assert text_shown == "…"


@pytest.mark.parametrize("source_kind", ["inline", "file", "missing_file", "ready", "background_file"])
@pytest.mark.parametrize("stdout", ["[exit code: 23]", "[exit code: 23]\n", "hello\n[exit code: 22]\n[exit code: 23]"])
def test_detail_normalization_never_deletes_stdout_markers(source_kind, stdout):
    ctx = ToolRenderContext(
        "bash", arguments={"command": "printf"}, status="ok", result_text=f"{stdout}\n[exit code: 0]", run_id="run-1"
    )
    reader = None
    if source_kind in {"file", "missing_file", "background_file"}:
        ctx.output = {"persisted": {"uri": "austere://tool-output/result.txt"}}
        raw = stdout if source_kind == "background_file" else ctx.result_text

        def reader(ref, offset):
            return ToolOutputPage(raw) if source_kind != "missing_file" else ToolOutputPage(error="missing")

    if source_kind == "background_file":
        ctx.name = "bash_output"
    source = get_renderer(ctx.name).render_details(ctx)
    if source_kind == "ready":
        source = ExecutionDetails(Text("header"), "", "", chunks=(stdout,), ready=True)
    for width in (80, 70, 100):
        source, _layout = details_module._prepare(source, OutputMargin(source, 2), width, reader, threading.Event())
        assert "".join(source.chunks) == stdout


@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
@pytest.mark.parametrize(
    ("source_kind", "error"),
    [("inline", ""), ("missing_file", "missing"), ("partial_file", "read_error"), ("no_reader", "unavailable")],
)
def test_background_detail_fallback_keeps_one_original_status(tool_name, source_kind, error):
    status = "exited with code 1"
    inline = f"status: {status}\noutput:\navailable preview\n[exit code: 23]"
    output = {"background_status": status}
    if source_kind != "inline":
        output["persisted"] = {"uri": "austere://tool-output/result.txt"}
    ctx = ToolRenderContext(tool_name, status="ok", result_text=inline, run_id="run-1", output=output)
    calls = []
    partial = "discarded partial\n" * 600

    def reader(ref, offset):
        calls.append(offset)
        if source_kind == "partial_file" and offset == 0:
            return ToolOutputPage(partial, len(partial))
        return ToolOutputPage(error=error)

    source = get_renderer(tool_name).render_details(ctx)
    for width in (80, 70, 100):
        source, layout = details_module._prepare(
            source, OutputMargin(source, 2), width, None if source_kind == "no_reader" else reader, threading.Event()
        )
        assert "".join(source.chunks) == inline
        assert source.error == error
        rendered = "\n".join(_plain(layout.rows()))
        assert rendered.count(f"status: {status}") == 1
        assert "discarded partial" not in rendered
        assert ("complete output unavailable" in rendered) == bool(error)
    expected_calls = {"partial_file": [0, len(partial)], "missing_file": [0]}.get(source_kind, [])
    assert calls == expected_calls


@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
@pytest.mark.parametrize("status", [None, "", 7])
def test_saved_background_details_do_not_invent_missing_status(tool_name, status):
    output = {"persisted": {"uri": "austere://tool-output/result.txt"}}
    if status is not None:
        output["background_status"] = status
    ctx = ToolRenderContext(tool_name, status="ok", result_text="preview", run_id="run-1", output=output)
    source = get_renderer(tool_name).render_details(ctx)
    assert source.reference_prefix == ""
    text = "saved output\n[exit code: 23]"
    ready, _layout = details_module._prepare(
        source, OutputMargin(source, 2), 80, lambda ref, offset: ToolOutputPage(text), threading.Event()
    )
    assert "".join(ready.chunks) == text


@pytest.mark.parametrize("tool_name", ["bash_kill", "shell_kill", "subagent_kill"])
def test_kill_details_do_not_add_background_output_prefix(tool_name):
    ctx = ToolRenderContext(
        tool_name,
        status="ok",
        result_text="killed",
        output={"background_status": "exited with code -9", "persisted": {"uri": "austere://tool-output/result.txt"}},
    )
    assert get_renderer(tool_name).render_details(ctx).reference_prefix == ""


async def _loaded_history(console, *, prefix=0):
    store = console.transcript = TranscriptStore()
    for index in range(prefix):
        store.append((f"earlier {index}",), {})
    ctx = ToolRenderContext(
        "bash",
        arguments={"command": "printf test"},
        status="ok",
        result_text="\n".join(f"line {i:04d}" for i in range(1000)) + "\n[exit code: 0]",
    )
    renderer = get_renderer("bash")
    block_id = console.print(renderer.render_result(ctx), details=renderer.render_details(ctx))
    store.set_expanded(True)
    manager = DetailController(store)
    manager.request(store.blocks[store.positions[block_id]], 80)
    await asyncio.gather(*(task for task, _ in tuple(manager.jobs.values())))
    viewport = TranscriptViewport(store)
    viewport.on_present = manager.presented
    return store, block_id, manager, viewport


def _hold_reindex(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = details_module.index_details

    def index(source, margin, width, cancel):
        if width == 70:
            entered.set()
            assert release.wait(3)
        return original(source, margin, width, cancel)

    monkeypatch.setattr(details_module, "index_details", index)
    return entered, release


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix,height", [(0, 1), (0, 20), (30, 20)])
async def test_resize_restores_the_detail_row_not_the_temporary_summary_row(
    recording_console, monkeypatch, prefix, height
):
    store, block_id, manager, viewport = await _loaded_history(recording_console, prefix=prefix)
    entered, release = _hold_reindex(monkeypatch)
    viewport.following = False
    viewport.anchor = block_id, 500
    before = _plain(viewport.layout(80, height).rows)
    try:
        viewport.layout(70, height).commit()
        assert await asyncio.to_thread(entered.wait, 2)
        release.set()
        await asyncio.gather(*(task for task, _ in tuple(manager.jobs.values())))
        after = _plain(viewport.layout(70, height).rows)
        assert viewport.anchor == (block_id, 500)
        assert after == before
    finally:
        release.set()
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("target_width", [75, 80])
async def test_latest_resize_wins_over_an_older_index(recording_console, monkeypatch, target_width):
    store, block_id, manager, viewport = await _loaded_history(recording_console)
    entered, release = _hold_reindex(monkeypatch)
    viewport.following = False
    viewport.anchor = block_id, 500
    viewport.layout(80, 1).commit()
    try:
        viewport.layout(70, 1).commit()
        assert await asyncio.to_thread(entered.wait, 2)
        older = next(task for (key, width, _generation), (task, _cancel) in manager.jobs.items() if width == 70)
        viewport.layout(target_width, 1).commit()
        latest = [task for (_key, width, _generation), (task, _cancel) in manager.jobs.items() if width == target_width]
        if latest:
            await asyncio.gather(*latest)
        viewport.layout(target_width, 1).commit()
        release.set()
        await older
        viewport.layout(target_width, 1).commit()
        assert store.blocks[store.positions[block_id]].detail_layout.width == target_width
        assert viewport.anchor == (block_id, 500)
    finally:
        release.set()
        await manager.close()


@pytest.mark.asyncio
async def test_returning_to_a_canceled_width_requests_a_new_index(recording_console, monkeypatch):
    store, block_id, manager, viewport = await _loaded_history(recording_console)
    entered, release = _hold_reindex(monkeypatch)
    repainted = asyncio.Event()
    store.on_change = repainted.set
    viewport.following = False
    viewport.anchor = block_id, 500
    viewport.layout(80, 1).commit()
    try:
        viewport.layout(70, 1).commit()
        assert await asyncio.to_thread(entered.wait, 2)
        viewport.layout(75, 1).commit()
        viewport.layout(70, 1).commit()
        release.set()
        await asyncio.gather(*(task for task, _cancel in tuple(manager.jobs.values())))
        assert repainted.is_set()
        viewport.layout(70, 1).commit()
        await asyncio.gather(*(task for task, _cancel in tuple(manager.jobs.values())))
        viewport.layout(70, 1).commit()
        assert viewport.anchor == (block_id, 500)
        assert store.blocks[store.positions[block_id]].detail_layout.width == 70
    finally:
        release.set()
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["scroll", "home", "end", "collapse", "selection", "clear"])
async def test_navigation_supersedes_pending_reflow(recording_console, monkeypatch, action):
    store, block_id, manager, viewport = await _loaded_history(recording_console)
    entered, release = _hold_reindex(monkeypatch)
    viewport.following = False
    viewport.anchor = block_id, 500
    viewport.layout(80, 1).commit()
    try:
        frame = viewport.layout(70, 1)
        frame.commit()
        assert await asyncio.to_thread(entered.wait, 2)
        if action == "scroll":
            viewport.scroll(-1)
        elif action == "home":
            viewport.home()
        elif action == "end":
            viewport.end()
        elif action == "collapse":
            viewport.cancel_reflow_anchor()
            store.set_expanded(False)
            manager.synchronize()
        elif action == "selection":
            selected = TranscriptSelection(viewport, 0, 0, frame=frame)
            selected.move(69, 0)
            selected.restore()
        else:
            store.clear()
            viewport.reset()
        expected = viewport.anchor
        release.set()
        await asyncio.gather(*(task for task, _cancel in tuple(manager.jobs.values())))
        viewport.layout(70, 1).commit()
        if action == "end":
            assert viewport.following
            assert "line 0999" in _plain(viewport.visible(70, 1))[0]
        else:
            assert viewport.anchor == expected
            assert viewport.anchor != (block_id, 500)
    finally:
        release.set()
        await manager.close()


@pytest.mark.asyncio
async def test_unpresented_reflow_does_not_override_a_new_scroll(recording_console, monkeypatch):
    store, block_id, manager, viewport = await _loaded_history(recording_console)
    entered, release = _hold_reindex(monkeypatch)
    viewport.following = False
    viewport.anchor = block_id, 500
    viewport.layout(80, 1).commit()
    try:
        viewport.layout(70, 1).commit()
        assert await asyncio.to_thread(entered.wait, 2)
        release.set()
        await asyncio.gather(*(task for task, _cancel in tuple(manager.jobs.values())))
        viewport.layout(70, 1)  # Measurement is not a displayed frame.
        viewport.scroll(-1)
        assert viewport.anchor == (block_id, 5)
    finally:
        release.set()
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("finish_before_copy", [False, True])
async def test_copy_during_reindex_uses_the_visible_summary(recording_console, monkeypatch, finish_before_copy):
    store, block_id, manager, viewport = await _loaded_history(recording_console)
    entered, release = _hold_reindex(monkeypatch)
    try:
        frame = viewport.layout(70, 20)
        frame.commit()
        lines = _plain(frame.rows)
        row = next(i for i, text in enumerate(lines) if "more lines" in text)
        selection = TranscriptSelection(viewport, 0, row, frame=frame)
        selection.move(69, row)
        chosen = selection.selected_range()
        assert chosen is not None
        assert await asyncio.to_thread(entered.wait, 2)
        if finish_before_copy:
            release.set()
            await asyncio.gather(*(task for task, _ in tuple(manager.jobs.values())))
        assert await chosen.text() == lines[row].strip()
    finally:
        release.set()
        await manager.close()

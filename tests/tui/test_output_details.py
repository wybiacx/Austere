from __future__ import annotations

import asyncio
import threading

import pytest

from austere.app.output_details import ToolOutputPage, ToolOutputReference, read_output_page
from austere.app.views import build_replay_view
from austere.core.context.history_store import HistoryStore
from austere.core.persistence.codec import restore_run, snapshot_run
from austere.core.persistence.tool_outputs import ToolOutputStore
from austere.core.runtime.run import Run
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.provider import OutputPersistenceKind, ToolOutputHandling
from austere.core.tools.contracts.result import PersistedToolOutput, ToolResult, ToolResultOutput
from austere.core.tools.flow.audit_events import _result_payload
from austere.core.tools.flow.journal import ToolInvocationRecord, ToolInvocationStatus
from austere.core.tools.flow.result_preparer import ToolResultPreparer
from austere.tui.console import create_console
from austere.tui.controls.details import DetailController
from austere.tui.controls.select import build_select_panel
from austere.tui.stream import print_run_replay
from austere.tui.tools import ToolRenderContext, get_renderer
from austere.tui.transcript import selection as selection_module
from austere.tui.transcript.model import TranscriptStore
from austere.tui.transcript.render import render_block
from austere.tui.transcript.selection import Position, SelectedRange
from austere.tui.transcript.viewport import TranscriptViewport
from tests.helpers.tui_input_app import _active, _controller, _press


def _put(store, text, *, reference=None, command="printf test"):
    console = create_console()
    console.transcript = store
    renderer = get_renderer("bash")
    output = {"persisted": {"uri": reference.uri}} if reference else {}
    ctx = ToolRenderContext(
        "bash",
        arguments={"command": command},
        status="ok",
        result_text=text,
        run_id=reference.run_id if reference else "run-1",
        output=output,
    )
    return console.print(renderer.render_result(ctx), details=renderer.render_details(ctx))


def _background_result(outputs, text, *, tool_name="bash_output", status="exited with code 1"):
    invocation = ToolInvocation(
        tool_name,
        {"task_id": "task-1"},
        run_id="run-1",
        node_id="tools",
        output_handling=ToolOutputHandling(OutputPersistenceKind.BACKGROUND),
    )
    result, _ = ToolResultPreparer(outputs).prepare(
        invocation,
        ToolResult(
            status="ok",
            text=f"status: {status}\noutput:\n{text}",
            output=ToolResultOutput(full_text=text, background_status=status),
        ),
        invocation_id="call-1",
    )
    return result


async def _prepare(store, manager, width=80):
    for block in tuple(store.blocks):
        manager.request(block, width)
    await asyncio.gather(*(job for job, _cancel in tuple(manager.jobs.values())))


@pytest.mark.asyncio
async def test_ctrl_o_toggles_all_details_and_preserves_input_and_reading_position():
    controller = _controller()
    for index in range(20):
        controller.transcript.append((f"old {index}",), {})
    block_id = _put(controller.transcript, "\n".join(f"line {i}" for i in range(20)), command="command " * 30)
    controller._buffer.text = "keep draft"
    controller.viewport.visible(80, 10)
    controller.viewport.scroll(-8)
    anchor = controller.viewport.anchor[0]
    _press(controller, "c-o")
    assert controller.transcript.expanded
    assert controller._buffer.text == "keep draft"
    assert controller.viewport.anchor[0] == anchor
    assert not controller.viewport.following
    await _prepare(controller.transcript, controller.details)
    block = controller.transcript.blocks[controller.transcript.positions[block_id]]
    expanded = render_block(block.for_display(True), 80)
    assert "line 19" in "\n".join("".join(text for _, text in row) for row in expanded)
    assert len(block.detail_layout.rows().cache) == 0
    _press(controller, "c-o")
    assert not controller.transcript.expanded
    assert controller._buffer.text == "keep draft"
    await controller.stop()


@pytest.mark.asyncio
async def test_ctrl_o_does_not_escape_modal_or_background_panel():
    controller = _controller(nav_chips=lambda: ("shell",), panel_task_ids=lambda _kind: ("task",))
    controller.modal.panel = build_select_panel("Approve", [("yes", "Yes"), ("no", "No")])
    assert not _active(controller, "c-o")
    controller.modal.panel = None
    controller._focused_chip = controller._expanded_chip = "shell"
    _press(controller, "c-o")
    assert not controller.transcript.expanded
    assert controller._buffer.text == ""
    assert controller._panel_open()
    await controller.stop()


@pytest.mark.asyncio
async def test_saved_full_output_loads_off_thread_and_uses_segmented_layout(tmp_path, monkeypatch):
    output_store = ToolOutputStore(tmp_path)
    text = "\n".join(f"{index:06d} 中文 output" for index in range(20_000))
    saved = output_store.write_text(run_id="run-1", invocation_id="call-1", text=text)
    store = TranscriptStore()
    block_id = _put(store, "truncated preview", reference=ToolOutputReference("run-1", saved.uri))
    ui_thread = threading.get_ident()

    def reader(reference, offset):
        assert threading.get_ident() != ui_thread
        return read_output_page(output_store, "run-1", reference, offset)

    manager = DetailController(store, reader)
    store.set_expanded(True)
    await _prepare(store, manager)
    block = store.blocks[store.positions[block_id]]
    assert block.detail_layout is not None
    rows = block.detail_layout.rows()
    assert "019999" in "".join(text for _, text in rows[-1])
    assert len(rows.cache) == 1
    assert len(rows.layout.pages) > 10
    # Segment layout and the copy renderer must describe exactly the same rows.
    selected = SelectedRange(
        store.snapshot(), 80, Position(block_id, len(rows) - 1, 0), Position(block_id, len(rows) - 1, 99)
    )
    seen = []
    original = selection_module.render_copy_layout

    def copy_page(part, width, **kwargs):
        seen.append(part)
        return original(part, width, **kwargs)

    monkeypatch.setattr(selection_module, "render_copy_layout", copy_page)
    copied = await selected.text()
    assert "019999 中文 output" in copied
    assert "truncated preview" not in copied
    assert seen == [block.detail_layout.pages[-1]]
    await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["bash_output", "shell_output"])
@pytest.mark.parametrize(
    "status",
    [
        "running",
        "running (wait timed out after 30s)",
        "exited with code 0",
        "exited with code 1",
        "exited with code -9",
    ],
)
async def test_saved_background_details_keep_status_and_complete_output(tmp_path, tool_name, status):
    outputs = ToolOutputStore(tmp_path)
    text = "\n".join(f"{index:06d} background output" for index in range(3000)) + "\n[exit code: 23]"
    result = _background_result(outputs, text, tool_name=tool_name, status=status)
    assert result.output.context_truncated
    assert result.output.persisted is not None
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    ctx = ToolRenderContext.from_payload(
        {
            "name": tool_name,
            "arguments": {"task_id": "task-1"},
            "run_id": "run-1",
            "status": result.status,
            "text": result.text,
            **_result_payload(result),
        }
    )
    renderer = get_renderer(tool_name)
    block_id = console.print(renderer.render_result(ctx), details=renderer.render_details(ctx))
    manager = DetailController(store, lambda ref, offset: read_output_page(outputs, "run-1", ref, offset))
    store.on_change = manager.synchronize
    store.set_expanded(True)
    expected = f"status: {status}\noutput:\n{text}"
    try:
        for width in (80, 70):
            await _prepare(store, manager, width)
            block = store.blocks[store.positions[block_id]]
            source = block.details[0].renderable
            assert "".join(source.chunks) == expected
            rows = block.detail_layout.rows()
            rendered = "\n".join("".join(t for _, t in row) for row in rows)
            assert rendered.count(f"status: {status}") == 1
            assert "002999 background output" in rendered
        selected = SelectedRange(
            store.snapshot(), 70, Position(block_id, 1, 0), Position(block_id, len(rows) - 1, 1000)
        )
        assert await selected.text() == expected
        store.set_expanded(False)
        store.set_expanded(True)
        await _prepare(store, manager)
        source = store.blocks[store.positions[block_id]].details[0].renderable
        assert "".join(source.chunks) == expected
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("history_only", [False, True])
@pytest.mark.parametrize("tool_name", ["bash", "bash_output", "shell_output"])
async def test_full_output_reference_survives_restoration_and_both_replay_paths(
    recording_console, tmp_path, history_only, tool_name
):
    outputs = ToolOutputStore(tmp_path)
    saved = outputs.write_text(run_id="run-1", invocation_id="call-1", text="complete saved result")
    background_status = "exited with code 1" if tool_name != "bash" else None
    arguments = {"task_id": "task-1"} if background_status else {"command": "test command"}
    result = ToolResult(
        status="ok",
        text=f"status: {background_status}\noutput:\npreview" if background_status else "preview",
        output=ToolResultOutput(
            background_status=background_status,
            context_truncated=True,
            persisted=PersistedToolOutput(str(saved.path), saved.uri, saved.chars, saved.sha256),
        ),
    )
    history = HistoryStore()
    history.append_tool_observation(ToolObservation("call-1", tool_name, arguments, result))
    restored = restore_run(snapshot_run(Run("run-1", history)))
    record = ToolInvocationRecord(
        invocation_id="inv-1",
        run_id="run-1",
        step_id="step-1",
        node_id="tools",
        tool_call_id="call-1",
        batch_index=0,
        tool_name=tool_name,
        arguments=arguments,
        status=ToolInvocationStatus.COMPLETED,
        result=result,
        created_at=1,
        updated_at=2,
    )
    view = build_replay_view(restored.history if history_only else restored, tool_records=[record])
    store = recording_console.transcript = TranscriptStore()
    print_run_replay(view)
    manager = DetailController(store, lambda ref, offset: read_output_page(outputs, "run-1", ref, offset))
    store.set_expanded(True)
    await _prepare(store, manager)
    text = "\n".join(
        "".join(t for _, t in row) for block in store.blocks for row in render_block(block.for_display(True), 80)
    )
    assert "complete saved result" in text
    assert "unavailable" not in text
    if background_status:
        assert text.count(f"status: {background_status}") == 1
    await manager.close()


@pytest.mark.asyncio
async def test_browsing_old_messages_does_not_load_offscreen_logs():
    store = TranscriptStore()
    for index in range(30):
        store.append((f"old {index}",), {})
    _put(store, "preview", reference=ToolOutputReference("run-1", "austere://tool-output/large.txt"))
    manager = DetailController(store, lambda ref, offset: ToolOutputPage("must not read"))
    viewport = TranscriptViewport(store)
    viewport.on_present = manager.presented
    store.set_expanded(True)
    viewport.home()
    viewport.layout(80, 5).commit()
    try:
        assert not manager.jobs
        viewport.end()
        frame = viewport.layout(80, 5)
        assert not manager.jobs  # Measurement alone never starts filesystem work.
        frame.commit()
        assert manager.jobs
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_missing_output_keeps_preview_and_reports_unavailability():
    store = TranscriptStore()
    block_id = _put(
        store, "available preview", reference=ToolOutputReference("run-1", "austere://tool-output/missing.txt")
    )
    manager = DetailController(store, lambda ref, offset: ToolOutputPage(error="missing"))
    store.set_expanded(True)
    await _prepare(store, manager)
    block = store.blocks[store.positions[block_id]]
    text = "\n".join("".join(t for _, t in row) for row in render_block(block.for_display(True), 80))
    assert "available preview" in text
    assert "unavailable" in text
    await manager.close()


@pytest.mark.asyncio
async def test_visible_large_neighbors_are_not_evicted_and_reloaded(monkeypatch):
    monkeypatch.setattr("austere.tui.controls.details._DETAIL_CACHE_CHARS", 1)
    store = TranscriptStore()
    first = _put(store, "first output")
    second = _put(store, "second output")
    manager = DetailController(store)
    viewport = TranscriptViewport(store)
    viewport.on_present = manager.presented
    store.set_expanded(True)
    viewport.layout(80, 100).commit()
    await asyncio.gather(*(task for task, _ in tuple(manager.jobs.values())))
    assert set(manager.loaded) == {first, second}
    assert all(block.detail_layout is not None for block in store.blocks)
    viewport.home()
    viewport.layout(80, 1).commit()
    assert set(manager.loaded) == {first}
    assert store.blocks[store.positions[second]].detail_layout is None
    await manager.close()


@pytest.mark.asyncio
async def test_removing_todo_does_not_collapse_an_unrelated_loaded_detail():
    store = TranscriptStore()
    block_id = _put(store, "\n".join(f"line {i}" for i in range(100)))
    store.set_tail("tasks", ("todo",), {})
    manager = DetailController(store)
    store.on_change = manager.synchronize
    store.set_expanded(True)
    await _prepare(store, manager)
    layout = store.blocks[store.positions[block_id]].detail_layout
    assert layout is not None
    store.set_tail("tasks", None)
    assert store.blocks[store.positions[block_id]].detail_layout is layout
    await manager.close()


@pytest.mark.asyncio
async def test_clear_cancels_read_and_does_not_publish_late_results():
    entered, release = threading.Event(), threading.Event()
    store = TranscriptStore()
    _put(store, "preview", reference=ToolOutputReference("run-1", "austere://tool-output/test.txt"))

    def reader(reference, offset):
        entered.set()
        assert release.wait(2)
        return ToolOutputPage("late text")

    manager = DetailController(store, reader)
    store.on_change = manager.synchronize
    store.set_expanded(True)
    manager.request(store.blocks[0], 80)
    await asyncio.to_thread(entered.wait, 2)
    store.clear()
    release.set()
    await manager.close()
    assert not store.blocks


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_target", ["worker", "close"])
async def test_cancellation_waits_for_the_physical_reader(cancel_target):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    store = TranscriptStore()
    _put(store, "preview", reference=ToolOutputReference("run-1", "austere://tool-output/test.txt"))

    def reader(reference, offset):
        entered.set()
        try:
            assert release.wait(2)
            return ToolOutputPage("result")
        finally:
            finished.set()

    manager = DetailController(store, reader)
    store.set_expanded(True)
    manager.request(store.blocks[0], 80)
    await asyncio.to_thread(entered.wait, 2)
    task = next(iter(manager.jobs.values()))[0] if cancel_target == "worker" else asyncio.create_task(manager.close())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    try:
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
    finally:
        release.set()
        await manager.close()


@pytest.mark.asyncio
async def test_detail_pages_match_full_render_across_blank_lines_and_unicode():
    store = TranscriptStore()
    content = "\n".join(("  中文 with spaces " * 4, "", "    indented", "")) * 1000
    block_id = _put(store, content)
    manager = DetailController(store)
    store.set_expanded(True)
    await _prepare(store, manager, 37)
    block = store.blocks[store.positions[block_id]]
    rows = block.detail_layout.rows()
    assert list(rows) == render_block(block.for_display(True), 37)
    selected = SelectedRange(store.snapshot(), 37, Position(block_id, 2, 0), Position(block_id, len(rows) - 1, 1000))
    assert await selected.text() == content.removesuffix("\n")
    viewport = TranscriptViewport(store)
    viewport.on_present = manager.presented
    assert viewport.visible(37, 5)
    await manager.close()

from __future__ import annotations

import asyncio
import threading

import pytest
from rich.cells import cell_len

from austere.app.output_details import ToolOutputPage, ToolOutputReference, read_output_page
from austere.app.replay import build_replay_view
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
from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH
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
@pytest.mark.parametrize(
    "case", ["write_new", "write_diff", "update_file", "web_fetch", "explore", "background_explore"]
)
@pytest.mark.parametrize("expanded_before_completion", [False, True])
@pytest.mark.parametrize("replay", ["live", "events", "history"])
async def test_tool_completions_expand_full_content(
    recording_console, tmp_path, case, expanded_before_completion, replay
):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.stream import on_event_v2

    outputs = ToolOutputStore(tmp_path)
    subagents = SubagentOutputStore(tmp_path)
    controller = _controller()
    store = recording_console.transcript = controller.transcript
    controller.details.reader = lambda ref, offset: read_output_page(
        outputs, "run-1", ref, offset, subagent_store=subagents
    )
    content = "\n".join(f"line {index}" for index in range(40)) + "\nDETAIL_LAST_LINE"
    payload = {"name": case, "status": "ok", "text": content, "arguments": {}, "run_id": "run-1"}
    kind = EventKind.TOOL_CALL_COMPLETED
    if case == "write_new":
        payload.update(name="write_file", arguments={"file_path": "x.py", "content": content}, text="written")
    elif case in {"write_diff", "update_file"}:
        full = "--- x.py\n+++ x.py\n@@ -1 +1,41 @@\n-old\n" + "\n".join("+" + line for line in content.splitlines())
        saved = outputs.write_text(run_id="run-1", invocation_id=case, text=full)
        payload.update(
            name="write_file" if case == "write_diff" else case,
            arguments={"file_path": "x.py"},
            text="updated",
            display_diff="--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+preview",
            display_metadata={"diff_output": {"persisted": {"uri": saved.uri}, "preview_truncated": True}},
        )
    elif case == "web_fetch":
        saved = outputs.write_text(run_id="run-1", invocation_id=case, text=content)
        payload.update(
            text="preview",
            arguments={"url": "https://example.com", "query": "Read"},
            output={"persisted": {"uri": saved.uri}},
            display_metadata={"web_fetch": {"url": "https://example.com"}},
        )
    elif case == "explore":
        subagents.write_text("run-1", "answer", content)
        payload.update(
            text="preview",
            arguments={"task": "Inspect", "run_in_background": False},
            output={"persisted": {"uri": "austere://subagent/answer.md"}},
            display_metadata={"subagent": {"status": "completed"}},
        )
    else:
        subagents.write_text("run-1", "answer", content)
        kind = EventKind.SUBAGENT_TASK_NOTIFIED
        payload = {
            "tasks": [
                {
                    "task_id": "answer",
                    "status": "completed",
                    "uri": "austere://subagent/answer.md",
                    "task": "Inspect",
                    "summary": "preview",
                    "summary_truncated": True,
                    "answer_persisted": True,
                    "cost": {"run_id": "child-run"},
                }
            ]
        }

    def shown():
        return "\n".join(
            "".join(t for _, t in row)
            for block in store.blocks
            for row in render_block(block.for_display(store.expanded), 80)
        )

    try:
        if expanded_before_completion:
            _press(controller, "c-o")
        event = Event("run-1", "", "tools", kind, payload)
        if replay == "live":
            on_event_v2(event)
        else:
            from austere.core.persistence.codec import _decode_tool_result

            run = Run("run-1", HistoryStore())
            if replay == "events" or case == "background_explore":
                run.events.append(event)
                view = build_replay_view(restore_run(snapshot_run(run)))
            else:
                result = _decode_tool_result(payload)
                args = payload["arguments"]
                run.history.append_tool_observation(ToolObservation("call", payload["name"], args, result))
                restored = restore_run(snapshot_run(run))
                record = ToolInvocationRecord(
                    invocation_id="inv",
                    run_id="run-1",
                    step_id="step",
                    node_id="tools",
                    tool_call_id="call",
                    batch_index=0,
                    tool_name=payload["name"],
                    arguments=args,
                    status=ToolInvocationStatus.COMPLETED,
                    result=result,
                    created_at=1,
                    updated_at=2,
                )
                view = build_replay_view(restored.history, tool_records=[record])
            print_run_replay(view)
        if not expanded_before_completion:
            assert "DETAIL_LAST_LINE" not in shown()
            _press(controller, "c-o")
        await _prepare(store, controller.details)
        assert "DETAIL_LAST_LINE" in shown()
        _press(controller, "c-o")
        assert "DETAIL_LAST_LINE" not in shown()
    finally:
        await controller.stop()


@pytest.mark.asyncio
async def test_legacy_web_fetch_details_keep_notice_after_loading_saved_markdown(tmp_path):
    outputs = ToolOutputStore(tmp_path)
    notice = "Source HTML truncated to 100 characters before extraction."
    saved_markdown = "# Saved content\n\nSAVED_ANSWER_LAST"
    invocation = ToolInvocation(
        "web_fetch",
        {"url": "https://example.com/huge"},
        run_id="run-1",
        node_id="tools",
        output_handling=ToolOutputHandling(OutputPersistenceKind.WEB_FETCH),
    )
    result, _ = ToolResultPreparer(outputs).prepare(
        invocation,
        ToolResult(
            status="ok",
            text=f"[Fetch]\nStatus: 200\nContent-Truncated: true\nNotice: {notice}\n\n[Content]\nINLINE_PREVIEW",
            output=ToolResultOutput(full_text=saved_markdown, source_truncated=True),
        ),
        invocation_id="legacy-fetch",
    )
    assert not result.display_metadata
    assert result.output.persisted is not None
    ctx = ToolRenderContext.from_payload(
        {
            "name": "web_fetch",
            "arguments": invocation.arguments,
            "run_id": invocation.run_id,
            "status": result.status,
            "text": result.text,
            **_result_payload(result),
        }
    )
    renderer = get_renderer("web_fetch")
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    block_id = console.print(renderer.render_result(ctx), details=renderer.render_details(ctx))
    manager = DetailController(store, lambda ref, offset: read_output_page(outputs, "run-1", ref, offset))
    store.set_expanded(True)
    try:
        for width in (80, 40):
            await _prepare(store, manager, width)
            block = store.blocks[store.positions[block_id]]
            source = block.details[0].renderable
            assert not source.error
            assert not source.truncated
            assert "".join(source.chunks) == saved_markdown
            rendered = "\n".join("".join(text for _, text in row) for row in block.detail_layout.rows())
            assert "SAVED_ANSWER_LAST" in rendered
            assert "INLINE_PREVIEW" not in rendered
            assert notice in " ".join(rendered.split())
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("body_format", ["markdown", "code", "diff"])
async def test_formatted_details_are_paged_off_thread_and_copy_matches_display(body_format, monkeypatch):
    from rich.text import Text

    from austere.tui.blocks.execution_details import ExecutionDetails
    from austere.tui.transcript import detail_layout as detail_layout_module

    lines = "\n".join(f"line_{index:04d} = '中文 value'" for index in range(320))
    if body_format == "markdown":
        table = "| name | value |\n| --- | --- |\n" + "\n".join(f"| table_{i:04d} | 中文 |" for i in range(180))
        text = (
            f"# Heading\n\n```python\n{lines}\n```\n\n{table}\n\n"
            "- List item\n  - Nested item\n\n[reference][link]\n\n[link]: https://example.com"
        )
    elif body_format == "diff":
        text = "--- a.py\n+++ b.py\n@@ -1 +1,320 @@\n-old\n" + "\n".join("+" + line for line in lines.splitlines())
        text += "\n@@ -500 +601 @@\n-second old\n+LAST_HUNK"
    else:
        text = lines
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    source = ExecutionDetails(Text("formatted"), "", text, body_format=body_format, language="python")
    block_id = console.print(Text("summary"), details=source)
    ui_thread = threading.get_ident()
    original_render = detail_layout_module.render_block

    def render(part, width):
        from austere.tui.transcript.detail_page import PreparedDetailPage

        if not isinstance(part.objects[0], PreparedDetailPage):
            assert threading.get_ident() != ui_thread
        return original_render(part, width)

    monkeypatch.setattr(detail_layout_module, "render_block", render)
    manager = DetailController(store)
    store.set_expanded(True)
    try:
        for width in (80, 37):
            await _prepare(store, manager, width)
            block = store.blocks[store.positions[block_id]]
            rows = block.detail_layout.rows()
            assert len(rows.layout.pages) > 2
            # The display cache never needs to render the full document again.
            assert list(rows) == render_block(block.for_display(True), width)
            assert "line_0319" in "\n".join("".join(t for _, t in row) for row in rows)
            selected = SelectedRange(
                store.snapshot(), width, Position(block_id, 1, 0), Position(block_id, len(rows) - 1, 999)
            )
            copied = await selected.text()
            assert "line_0319" in copied
            if body_format == "markdown":
                assert "```" not in copied
                assert "[link]:" not in copied
                assert "reference" in copied
                assert "table_0179" in copied
                assert "Nested item" in copied
            else:
                assert "320" in copied
                if body_format == "diff":
                    assert "601" in copied
                    assert "LAST_HUNK" in copied
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_markdown_copy_preserves_soft_wraps_across_pages_and_maps_source_once(monkeypatch):
    from rich.text import Text

    from austere.tui.blocks.execution_details import ExecutionDetails
    from austere.tui.transcript import copy_map

    paragraph = " ".join(f"value{index}" for index in range(1100))
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    block_id = console.print("summary", details=ExecutionDetails(Text("head"), "", paragraph, body_format="markdown"))
    manager = DetailController(store)
    store.set_expanded(True)
    try:
        await _prepare(store, manager, 37)
        block = store.blocks[store.positions[block_id]]
        rows = block.detail_layout.rows()
        assert len(rows.layout.pages) >= 4
        calls = []
        original = copy_map.render_copy_layout

        def render(part, width, **kwargs):
            calls.append(part)
            return original(part, width, **kwargs)

        monkeypatch.setattr(copy_map, "render_copy_layout", render)
        selected = SelectedRange(store.snapshot(), 37, Position(block_id, 1, 0), Position(block_id, len(rows) - 1, 999))
        assert await selected.text() == paragraph
        assert len(calls) == 1
    finally:
        await manager.close()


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


# Both aliases share render_details; keep full paging/copy coverage without a status product.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "status"),
    [
        ("bash_output", "running (wait timed out after 30s)"),
        ("shell_output", "exited with code -9"),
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
@pytest.mark.parametrize("tool_name", ["write_file", "update_file", "web_fetch", "explore"])
@pytest.mark.parametrize("status", ["ok", "error", "timeout"])
async def test_missing_tool_details_keep_available_content(tool_name, status):
    from austere.tui.blocks.execution_details import ExecutionDetails

    preview = "PARTIAL_FINDING"
    metadata = {}
    display_diff = ""
    if tool_name in {"write_file", "update_file"}:
        display_diff = "--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+PARTIAL_FINDING\n... [diff truncated to 65536 chars]"
        metadata = {
            "diff_output": {"persisted": {"uri": "austere://tool-output/missing.txt"}, "preview_truncated": True}
        }
    ctx = ToolRenderContext(
        tool_name,
        arguments={"file_path": "x.py", "task": "Inspect", "url": "https://example.com"},
        status=status,
        result_text=preview,
        display_diff=display_diff,
        display_metadata=metadata,
        run_id="run-1",
        output={"persisted": {"uri": "austere://tool-output/missing.txt"}, "context_truncated": True},
    )
    source = get_renderer(tool_name).render_details(ctx)
    assert isinstance(source, ExecutionDetails)
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    block_id = console.print("summary", details=source)
    manager = DetailController(store, lambda ref, offset: ToolOutputPage(error="missing"))
    store.set_expanded(True)
    try:
        await _prepare(store, manager)
        block = store.blocks[store.positions[block_id]]
        rendered = "\n".join("".join(text for _, text in row) for row in block.detail_layout.rows())
        assert "PARTIAL_FINDING" in rendered
        if tool_name not in {"write_file", "update_file"} or status == "ok":
            assert "complete output unavailable: missing" in rendered
            assert "saved preview may be incomplete" in rendered
    finally:
        await manager.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "partial", "error", "timeout"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_background_details_without_saved_answer_keep_fallback(status, legacy):
    from austere.app.views import SubagentNoticeTask
    from austere.tui.tools import render_subagent_notice_details

    row = SubagentNoticeTask(
        "task",
        status,
        "",
        "Inspect",
        "PARTIAL_FINDING\n\nFALLBACK_LAST",
        {},
        summary_truncated=None if legacy else False,
        answer_persisted=None if legacy else False,
    )
    source = render_subagent_notice_details(row, run_id="run-1")
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    block_id = console.print("summary", details=source)
    manager = DetailController(store, lambda *_: pytest.fail("no saved answer to read"))
    store.set_expanded(True)
    try:
        await _prepare(store, manager)
        rows = store.blocks[store.positions[block_id]].detail_layout.rows()
        rendered = "\n".join("".join(text for _, text in line) for line in rows)
        assert "FALLBACK_LAST" in rendered
        assert ("saved preview may be incomplete" in rendered) == legacy
        assert ("answer was not saved" in rendered) != legacy
        assert "complete output unavailable" not in rendered
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_legacy_diff_without_reference_reports_missing_tail():
    diff = "--- x.py\n+++ x.py\n@@ -1 +1 @@\n-old\n+PREFIX\n... [diff truncated to 65536 chars]"
    ctx = ToolRenderContext("update_file", status="ok", display_diff=diff, arguments={"file_path": "x.py"})
    store = TranscriptStore()
    console = create_console()
    console.transcript = store
    block_id = console.print("summary", details=get_renderer("update_file").render_details(ctx))
    manager = DetailController(store, lambda *_: pytest.fail("legacy result has no full diff reference"))
    store.set_expanded(True)
    try:
        await _prepare(store, manager)
        rows = store.blocks[store.positions[block_id]].detail_layout.rows()
        rendered = "\n".join("".join(text for _, text in line) for line in rows)
        assert "PREFIX" in rendered
        assert "saved preview may be incomplete" in rendered
        assert "diff truncated to" not in rendered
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


@pytest.mark.asyncio
async def test_ansi_details_keep_cross_chunk_color_and_copy_after_resize(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    content = "\n".join(f"  line {index:04d} 中文 " + "word " * 20 for index in range(200))
    raw = "\x1b[38;2;12;34;56m" + content + "\x1b[0m"
    store = TranscriptStore()
    block_id = _put(store, raw)
    manager = DetailController(store)
    store.set_expanded(True)
    try:
        for width in (152, 40, 80):
            await _prepare(store, manager, width)
            block = store.blocks[store.positions[block_id]]
            source = block.details[0].renderable
            assert "".join(source.chunks) == raw
            assert len(source.chunks) > 1
            rows = list(block.detail_layout.rows())
            assert rows == render_block(block.for_display(True), width)
            assert all(
                cell_len("".join(text for _, text in row)[6:]) <= min(COMMAND_MAX_WIDTH, width - 8) for row in rows[2:]
            )
            assert all("#0c2238" in style for row in rows[2:] for style, text in row if "line" in text)
            chosen = SelectedRange(
                store.snapshot(), width, Position(block_id, 2, 0), Position(block_id, len(rows) - 1, 1000)
            )
            assert await chosen.text() == content
    finally:
        await manager.close()

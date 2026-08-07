"""ReplInputController + the above-box execution region / status row."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from austere.app.attachments import MAX_IMAGE_ATTACHMENT_BYTES, PromptSubmission
from austere.core.tools.flow.policy import PolicySet
from austere.tui import display as v2_display
from austere.tui import input_app as input_app_module
from austere.tui.adapter import TerminalAdapter
from austere.tui.clipboard import ClipboardContent
from austere.tui.input_app import ReplInputController


def _controller(notify=None, status_row=None) -> ReplInputController:
    with create_app_session(input=DummyInput(), output=DummyOutput()):
        return ReplInputController(
            status_row=status_row or (lambda: []),
            exec_region=lambda: [],
            cycle_approval_mode=lambda: None,
            notify=notify,
        )


def _patch_clipboard(monkeypatch, content: ClipboardContent) -> None:
    monkeypatch.setattr(input_app_module, "read_clipboard", lambda: content)


def _bindings(controller: ReplInputController):
    return {binding.keys: binding for binding in controller._app.key_bindings.bindings}


def test_controller_binds_expected_keys():
    keys = _bindings(_controller())
    assert ("c-l",) in keys
    assert ("c-j",) in keys
    assert ("c-v",) in keys
    assert ("escape", "v") in keys
    assert ("escape",) in keys
    # Double-Esc rollback is back, now gated: it only reinterprets the idle case
    # (empty queue, no running turn), so retracting pending lines cannot misfire.
    assert ("escape", "escape") in keys


def test_escape_key_timeouts_are_both_shortened():
    # A lone Esc waits on ttimeoutlen (parser) AND timeoutlen (the ("escape","v")
    # prefix). Leaving timeoutlen at its 1.0s default made Esc register ~1s late;
    # dropping it to 0.05s was too tight for Alt+V on a real terminal.
    app = _controller()._app
    assert app.ttimeoutlen == 0.05
    assert app.timeoutlen == 0.1


def test_escape_stops_when_no_pending():
    controller = _controller()
    binding = _bindings(controller)[("escape",)]
    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))
    assert controller.stop_event.is_set()


def test_escape_retracts_last_pending_before_stopping():
    controller = _controller()
    controller._submit("first")
    controller._submit("second")
    binding = _bindings(controller)[("escape",)]
    ev = SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    binding.handler(ev)
    assert controller.pending() == ["first"]  # retracted the last one
    assert not controller.stop_event.is_set()
    binding.handler(ev)
    assert controller.pending() == []
    assert not controller.stop_event.is_set()
    binding.handler(ev)  # queue empty -> now it stops
    assert controller.stop_event.is_set()


def test_escape_retract_uses_urgent_redraw_when_safe():
    controller = _controller()
    controller._submit("first")
    binding = _bindings(controller)[("escape",)]
    calls: list[str] = []
    ev = SimpleNamespace(
        app=SimpleNamespace(
            is_running=True,
            _running_in_terminal=False,
            _redraw=lambda: calls.append("redraw"),
            invalidate=lambda: calls.append("invalidate"),
        )
    )

    binding.handler(ev)

    assert controller.pending() == []
    assert calls == ["redraw"]


def test_escape_retract_falls_back_to_invalidate_during_terminal_output():
    controller = _controller()
    controller._submit("first")
    binding = _bindings(controller)[("escape",)]
    calls: list[str] = []
    ev = SimpleNamespace(
        app=SimpleNamespace(
            is_running=True,
            _running_in_terminal=True,
            _redraw=lambda: calls.append("redraw"),
            invalidate=lambda: calls.append("invalidate"),
        )
    )

    binding.handler(ev)

    assert controller.pending() == []
    assert calls == ["invalidate"]


def test_double_escape_queues_rollback_when_idle():
    controller = _controller()
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller.pending() == ["/rollback"]
    assert not controller.stop_event.is_set()


def test_double_escape_retracts_two_queued_lines_instead_of_rolling_back():
    controller = _controller()
    for text in ("first", "second", "third"):
        controller._submit(text)
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller.pending() == ["first"]  # exactly two single-Esc presses
    assert not controller.stop_event.is_set()


def test_double_escape_stops_the_turn_instead_of_rolling_back():
    controller = _controller()
    controller._is_turn_active = lambda: True
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller.stop_event.is_set()
    assert controller.pending() == []


@pytest.mark.asyncio
async def test_double_escape_only_cancels_the_exit_confirmation():
    controller = _controller()
    controller._arm_exit_confirm()
    binding = _bindings(controller)[("escape", "escape")]

    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._exit_confirm_active is False
    assert controller.pending() == []
    assert not controller.stop_event.is_set()


@pytest.mark.asyncio
async def test_set_draft_replaces_the_current_draft(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    epoch = controller._buffer_epoch

    controller.set_draft("回填的原文\n第二行")

    assert controller._buffer.text == "回填的原文\n第二行"
    assert controller._buffer.cursor_position == len(controller._buffer.text)
    # The overwritten draft's pasted image must not re-bind to the new text.
    assert controller._draft_attachments == {}
    assert controller._buffer_epoch == epoch + 1


def test_accept_handler_queues_and_clears():
    controller = _controller()
    controller._buffer.text = "hello"
    keep = controller._accept(controller._buffer)
    assert keep is False  # buffer is cleared after accept
    assert controller.pending() == ["hello"]


def test_accept_handler_ignores_blank_input():
    controller = _controller()
    for blank in ("", "   ", "\n", "  \t "):
        controller._buffer.text = blank
        assert controller._accept(controller._buffer) is False
    assert controller.pending() == []  # nothing queued for blank Enter


@pytest.mark.asyncio
async def test_paste_image_inserts_placeholder_and_accept_binds_spec(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    controller._buffer.text = "describe "
    controller._buffer.cursor_position = len(controller._buffer.text)

    await controller._paste_from_clipboard()

    assert controller._buffer.text == "describe [image #1] "
    controller._accept(controller._buffer)
    submission = await controller.next_submission()
    assert submission.text == "describe [image #1] "
    assert len(submission.attachments) == 1
    spec = submission.attachments[0]
    assert spec.data == b"png bytes"
    assert spec.mime_type == "image/png"
    assert spec.name == "clipboard-image-1.png"
    assert controller._draft_attachments == {}  # drafts consumed by accept


@pytest.mark.asyncio
async def test_alt_v_pastes_without_triggering_escape(monkeypatch):
    controller = _controller()
    controller._submit("already queued")
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    binding = _bindings(controller)[("escape", "v")]
    invalidated: list[bool] = []

    await binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: invalidated.append(True))))

    assert controller.pending() == ["already queued"]
    assert not controller.stop_event.is_set()
    assert controller._buffer.text == "[image #1] "
    assert len(controller._draft_attachments) == 1
    assert invalidated == [True]


@pytest.mark.asyncio
async def test_alt_v_text_falls_back_to_plain_insert(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="text", text="pasted words"))
    binding = _bindings(controller)[("escape", "v")]

    await binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._buffer.text == "pasted words"
    assert controller._draft_attachments == {}
    assert not controller.stop_event.is_set()


@pytest.mark.asyncio
async def test_deleting_placeholder_drops_the_attachment(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()

    controller._buffer.text = "no image after all"
    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert submission.attachments == ()
    assert controller._draft_attachments == {}  # deleted draft is discarded too


@pytest.mark.asyncio
async def test_paste_two_images_binds_in_order_of_appearance(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"first", mime_type="image/png"))
    await controller._paste_from_clipboard()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"second", mime_type="image/png"))
    await controller._paste_from_clipboard()

    # Reorder the placeholders: the bound attachments follow text order.
    controller._buffer.text = "[image #2] before [image #1]"
    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert [spec.data for spec in submission.attachments] == [b"second", b"first"]


@pytest.mark.asyncio
async def test_paste_placeholder_only_is_submittable(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()

    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert submission.text.strip() == "[image #1]"
    assert len(submission.attachments) == 1


@pytest.mark.asyncio
async def test_paste_oversized_image_notifies_and_leaves_buffer(monkeypatch):
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    oversized = b"x" * (MAX_IMAGE_ATTACHMENT_BYTES + 1)
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=oversized, mime_type="image/png"))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == ""
    assert controller._draft_attachments == {}
    assert notes and notes[0][1] is True  # error notification


@pytest.mark.asyncio
async def test_paste_image_file_reference_binds_path_spec(monkeypatch, tmp_path):
    image_path = tmp_path / "shot.png"
    image_path.write_bytes(b"png bytes")
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="file", path=str(image_path)))

    await controller._paste_from_clipboard()
    controller._accept(controller._buffer)

    submission = await controller.next_submission()
    assert submission.text.strip() == "[image #1]"
    spec = submission.attachments[0]
    assert spec.data is None
    assert str(spec.path) == str(image_path)
    assert spec.mime_type == "image/png"


@pytest.mark.asyncio
async def test_paste_non_image_file_reference_notifies_error(monkeypatch, tmp_path):
    document = tmp_path / "notes.txt"
    document.write_text("hello")
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    _patch_clipboard(monkeypatch, ClipboardContent(kind="file", path=str(document)))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == ""
    assert notes and notes[0][1] is True


@pytest.mark.asyncio
async def test_paste_text_falls_back_to_plain_insert(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="text", text="pasted words"))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == "pasted words"
    assert controller._draft_attachments == {}


@pytest.mark.asyncio
async def test_clear_input_discards_pasted_drafts(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    assert controller._draft_attachments

    binding = _bindings(controller)[("c-l",)]
    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))

    assert controller._draft_attachments == {}
    # Re-typing (or history-recalling) the old placeholder must not re-bind
    # the abandoned image.
    controller._buffer.text = "look at [image #1]"
    controller._accept(controller._buffer)
    submission = await controller.next_submission()
    assert submission.attachments == ()


@pytest.mark.asyncio
async def test_ctrl_c_discards_pasted_drafts(monkeypatch):
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png"))
    await controller._paste_from_clipboard()
    assert controller._draft_attachments

    binding = _bindings(controller)[("c-c",)]
    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-c")],
            app=SimpleNamespace(exit=lambda **kw: None, invalidate=lambda: None),
        )
    )

    assert controller._draft_attachments == {}
    assert controller._buffer.text == ""


def _gated_clipboard(monkeypatch, content: ClipboardContent) -> threading.Event:
    """Patch read_clipboard to block until the returned event is set."""
    release = threading.Event()

    def slow_read() -> ClipboardContent:
        release.wait(2)
        return content

    monkeypatch.setattr(input_app_module, "read_clipboard", slow_read)
    return release


@pytest.mark.asyncio
async def test_paste_finishing_after_submit_is_discarded(monkeypatch):
    # An async clipboard read outliving the draft it was started in must NOT
    # insert its placeholder into the next message's buffer.
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    release = _gated_clipboard(
        monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png")
    )
    controller._buffer.text = "message A"

    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)  # the paste captured its epoch and awaits the read
    controller._accept(controller._buffer)  # user submits mid-read
    controller._buffer.reset()  # prompt_toolkit clears the buffer after accept
    release.set()
    await task

    submission = await controller.next_submission()
    assert submission == PromptSubmission(text="message A")  # no attachment
    assert controller._buffer.text == ""  # nothing leaked into the next draft
    assert controller._draft_attachments == {}
    assert any("discarded" in message for message, _error in notes)


@pytest.mark.asyncio
async def test_paste_finishing_after_clear_input_is_discarded(monkeypatch):
    controller = _controller()
    release = _gated_clipboard(
        monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png")
    )
    controller._buffer.text = "half typed"

    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)
    binding = _bindings(controller)[("c-l",)]
    binding.handler(SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None)))
    release.set()
    await task

    assert controller._buffer.text == ""
    assert controller._draft_attachments == {}


@pytest.mark.asyncio
async def test_paste_finishing_in_same_draft_still_attaches(monkeypatch):
    # Control case for the epoch guard: no submit/clear between start and
    # finish — the slow paste must still land in the current draft.
    controller = _controller()
    release = _gated_clipboard(
        monkeypatch, ClipboardContent(kind="image", data=b"png bytes", mime_type="image/png")
    )
    controller._buffer.text = "describe "
    controller._buffer.cursor_position = len(controller._buffer.text)

    task = asyncio.create_task(controller._paste_from_clipboard())
    await asyncio.sleep(0)
    release.set()
    await task

    assert controller._buffer.text == "describe [image #1] "
    assert len(controller._draft_attachments) == 1


@pytest.mark.asyncio
async def test_paste_empty_clipboard_notifies_hint(monkeypatch):
    notes: list[tuple[str, bool]] = []
    controller = _controller(notify=lambda message, error: notes.append((message, error)))
    _patch_clipboard(monkeypatch, ClipboardContent(kind="empty"))

    await controller._paste_from_clipboard()

    assert controller._buffer.text == ""
    assert notes and notes[0][1] is False  # hint, not an error


@pytest.mark.asyncio
async def test_next_submission_returns_queued_text():
    controller = _controller()
    controller._submit("hello")
    assert (await controller.next_submission()) == PromptSubmission(text="hello")


@pytest.mark.asyncio
async def test_next_submission_drains_in_order_and_clears_pending():
    controller = _controller()
    controller._submit("one")
    controller._submit("two")
    assert (await controller.next_submission()).text == "one"
    assert controller.pending() == ["two"]
    assert (await controller.next_submission()).text == "two"
    assert controller.pending() == []


@pytest.mark.asyncio
async def test_next_submission_reraises_interrupt():
    controller = _controller()
    controller._signal_interrupt(EOFError())
    with pytest.raises(EOFError):
        await controller.next_submission()


def test_pending_fragments_render_indented_marker():
    controller = _controller()
    controller._submit("do a thing")
    text = "".join(fragment for _style, fragment in controller._pending_fragments())
    assert "  > do a thing" in text


def test_prefill_input_is_a_noop_without_a_running_input_owner():
    # Non-tty / modal one-shot reads have no draft to fill; must not crash.
    frontend = TerminalAdapter(PolicySet())
    assert frontend._controller is None

    frontend.prefill_input("rolled back text")


def test_prefill_input_sets_the_controller_draft():
    frontend = TerminalAdapter(PolicySet())
    controller = _controller()
    frontend._controller = controller
    controller._loop_task = SimpleNamespace(done=lambda: False)  # pretend it runs

    frontend.prefill_input("rolled back text")

    assert controller._buffer.text == "rolled back text"


def test_exec_region_empty_while_idle():
    frontend = TerminalAdapter(PolicySet())
    v2_display.reset_display()
    assert frontend._exec_region() == []


def test_exec_region_empty_when_turn_inactive_even_if_streaming(recording_console):
    frontend = TerminalAdapter(PolicySet())
    v2_display.get_display().feed_markdown("hi")
    try:
        assert frontend._exec_region() == []  # spinner only shows during a turn
    finally:
        v2_display.get_display().hide()


def test_exec_region_shows_spinner_during_turn(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.feed_markdown("hi")
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "Esc stop" in text
    finally:
        display.hide()


def test_execution_row_capitalizes_label_dims_glyph_and_shimmers():
    from austere.tui.adapter import _execution_row

    frags = _execution_row("working", 3.0)
    # The turning glyph is a dim anchor — not the bright accent spinner class.
    assert frags[0][0] == "class:toolbar.spinner.dim"
    assert frags[0][1].endswith(" ")
    text = "".join(fragment for _style, fragment in frags)
    # Leading word capitalized; the rest of the line intact.
    assert "Working" in text and "working" not in text
    assert "Esc stop" in text
    # The text beside the glyph carries a per-char fg:#rrggbb shimmer.
    assert frags[1:] and all(style.startswith("fg:#") for style, _t in frags[1:])


def test_exec_region_includes_tool_tail_during_turn(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", [("stdout", "compiling"), ("stderr", "warn")])
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        assert "compiling" in text
        # stderr renders like stdout — no "[stderr]" marker.
        assert "warn" in text
        assert "[stderr]" not in text
        assert "Running" in text
    finally:
        display.hide()


def test_exec_region_tail_head_shows_running_command(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.show_tool_output_lines("bash", [("stdout", "collecting tests")], command="uv run pytest -q")
    try:
        text = "".join(fragment for _style, fragment in frontend._exec_region())
        # The command lives on its own line (mirroring the committed block), the
        # head is just the tool name — not folded into `Bash · <command>`.
        assert "uv run pytest -q" in text
        assert "Bash · uv run pytest -q" not in text
        assert "Bash · output" not in text
        assert "collecting tests" in text
    finally:
        display.hide()


def test_live_and_committed_command_wrap_identically(recording_console):
    # The live tail and the committed transcript must render the command the same
    # way — same wrap points, same … truncation — so a narrow terminal or a wide
    # command never reflows on the live→committed handoff.
    from austere.tui.adapter import _clamped_command_lines
    from austere.tui.tool_renderers import ToolRenderContext, get_renderer

    recording_console.width = 24
    command = "uv run pytest " + "tests/tui/test_events.py " * 4

    renderer = get_renderer("bash")
    live = [line.strip() for line in _clamped_command_lines(command, renderer.live_context_max_lines)]

    ctx = ToolRenderContext(
        name="bash", status="ok", result_text="out\n[exit code: 0]", arguments={"command": command}
    )
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Bash" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 2  # the narrow width forces the two-line clamp in both


def test_live_and_committed_explore_task_wrap_identically(recording_console):
    # Same invariant for the exploration subagent, whose identifier line is the
    # task and whose budget is one line — live and committed read that budget
    # from the same renderer, so they cannot disagree.
    from austere.tui.adapter import _clamped_command_lines
    from austere.tui.tool_renderers import ToolRenderContext, get_renderer

    recording_console.width = 24
    task = "map every path-validation site in the repo and say what gates it"

    renderer = get_renderer("explore")
    live = [line.strip() for line in _clamped_command_lines(task, renderer.live_context_max_lines)]

    ctx = ToolRenderContext(name="explore", status="ok", result_text="paths.py:88", arguments={"task": task})
    recording_console.print(renderer.render_merged_result(ctx))
    rows = [line.rstrip() for line in recording_console.export_text().splitlines()]
    head_i = next(i for i, line in enumerate(rows) if "Explore" in line)
    branch_i = next(i for i, line in enumerate(rows) if "⎿" in line)
    committed = [line.strip() for line in rows[head_i + 1 : branch_i] if line.strip()]

    assert live == committed
    assert len(live) == 1
    assert live[0].endswith("…")


def _tail_command_text(rows) -> str:
    # Everything below the bare tool-name head, before the ⎿ output branch.
    command_rows = []
    for row in rows[1:]:
        text = "".join(t for _s, t in row)
        if "⎿" in text:
            break
        if text.strip():
            command_rows.append(text.strip())
    return " ".join(command_rows)


def test_tool_tail_multiline_command_collapses_and_keeps_all_tokens(recording_console):
    from austere.tui.adapter import _tool_tail_rows
    from austere.tui.display import ToolTail

    recording_console.width = 60
    # A short multi-line script must NOT lose its trailing `done`: newlines
    # collapse to single spaces before the two-line clamp, so every token stays.
    command = 'for f in *.txt; do\n  wc -l "$f"\ndone'
    rows = _tool_tail_rows(ToolTail("bash", (), command=command), elapsed=0.0)
    text = _tail_command_text(rows)
    assert "\n" not in text
    assert 'do wc -l "$f" done' in text  # collapsed, contiguous, nothing dropped
    assert not text.endswith("…")  # short enough that no truncation is needed


def test_tool_tail_rows_clamp_long_command_to_two_lines(recording_console):
    from austere.tui.adapter import _tool_tail_rows
    from austere.tui.display import ToolTail

    recording_console.width = 40
    command = "echo " + "x" * 200
    rows = _tool_tail_rows(ToolTail("bash", (), command=command), elapsed=0.0)
    # Head (row 0) is the bare tool name; the command occupies at most two
    # width-wrapped lines below it, the last cropped with an ellipsis.
    command_rows = [r for r in rows[1:] if "".join(t for _s, t in r).strip()]
    command_lines = ["".join(t for _s, t in r) for r in command_rows]
    assert 1 <= len(command_lines) <= 2
    assert all("\n" not in line for line in command_lines)
    assert command_lines[-1].rstrip().endswith("…")


def test_format_elapsed_uses_minutes_over_60s():
    from austere.tui.layout import format_elapsed

    assert format_elapsed(0.0) == "0s"
    assert format_elapsed(59.9) == "59s"
    assert format_elapsed(60.0) == "1m 0s"
    assert format_elapsed(190.6) == "3m 10s"


def test_executed_turn_prints_done_marker_to_scrollback(recording_console):
    from austere.tui.events import _DONE_WORDS

    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()  # marks a real graph execution
    frontend._end_turn()
    out = recording_console.export_text()
    # The success word is capitalized and rotates through a small set.
    assert any(f"✓ {word.capitalize()}" in out for word in _DONE_WORDS)
    assert "0s" in out
    # The live region is execution-only: nothing lingers after the turn.
    assert frontend._exec_region() == []


def test_stopped_turn_prints_stopped_marker_to_scrollback(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "stopped"
    frontend._end_turn()
    out = recording_console.export_text()
    assert "✕ stopped" in out
    assert "done" not in out


def test_canceled_turn_prints_canceled_marker_to_scrollback(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend._turn_outcome = "canceled"
    frontend._end_turn()
    assert "✕ canceled" in recording_console.export_text()


def _turn_finished_event(payload):
    from austere.core.runtime.event import Event, EventKind

    return Event(run_id="run-1", step_id="", node_id="", kind=EventKind.TURN_FINISHED, payload=payload)


def test_adapter_intercepts_turn_finished_event_without_printing(recording_console):
    # live 路径：事件被拦截存起来，渲染必须等 _end_turn；事件到达时不打印。
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 87000, "outcome": "ok"}))
    assert recording_console.export_text() == ""
    assert frontend._turn_finished_payload == {"duration_ms": 87000, "outcome": "ok"}


def test_end_turn_renders_from_turn_finished_payload(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 87000, "outcome": "ok"}))
    frontend._end_turn()
    out = recording_console.export_text()
    assert "1m 27s" in out  # payload 时长优先于本地 monotonic 计时
    assert "✓" in out


def test_end_turn_renders_error_outcome_from_payload(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 2000, "outcome": "error"}))
    frontend._end_turn()
    out = recording_console.export_text()
    assert "✕ error" in out
    assert "2s" in out


def test_end_turn_local_outcome_beats_payload_ok(recording_console):
    # 审批菜单 fallback cancel 只有 adapter 知道（没有 approval_canceled 的
    # step outcome），本地非 None 的 outcome 必须压过事件里的 "ok"。
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 2000, "outcome": "ok"}))
    frontend._turn_outcome = "canceled"
    frontend._end_turn()
    assert "✕ canceled" in recording_console.export_text()


def test_begin_turn_clears_stale_turn_finished_payload(recording_console):
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()
    frontend.reset_run_events()
    frontend.on_event(_turn_finished_event({"duration_ms": 87000, "outcome": "error"}))
    frontend._end_turn()
    frontend._begin_turn()
    assert frontend._turn_finished_payload is None


def test_command_turn_prints_no_done_marker(recording_console):
    # A turn that begins but never runs a graph (a REPL command) prints nothing.
    frontend = TerminalAdapter(PolicySet())
    frontend._begin_turn()  # ticker no-ops without a running loop
    frontend._end_turn()
    assert recording_console.export_text() == ""
    assert frontend._exec_region() == []


def test_signal_interrupt_keeps_active_set():
    # Regression: clearing _active here would freeze the prompt if the REPL
    # continues after KeyboardInterrupt instead of exiting.
    controller = _controller()
    assert controller._active.is_set()
    controller._signal_interrupt(KeyboardInterrupt())
    assert controller._active.is_set()
    assert controller._interrupt_pending is True


def _ctrl_c_event(exited: list[dict] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        key_sequence=[SimpleNamespace(key="c-c")],
        app=SimpleNamespace(
            exit=lambda **kw: exited.append(kw) if exited is not None else None,
            invalidate=lambda: None,
        ),
    )


@pytest.mark.asyncio
async def test_first_ctrl_c_clears_line_and_arms_exit_confirmation():
    controller = _controller()
    controller._buffer.text = "half typed"
    exited: list[dict] = []

    _bindings(controller)[("c-c",)].handler(_ctrl_c_event(exited))

    assert controller._buffer.text == ""  # still bash-like: the line is cleared
    assert controller._interrupt_pending is False  # but the REPL is NOT left
    assert not exited  # the app keeps running; the prompt does not blink
    assert controller._exit_confirm_active is True
    # The confirmation takes the status row over instead of adding a line.
    text = "".join(fragment for _style, fragment in controller._status_fragments())
    assert "press Ctrl+C again to exit" in text


@pytest.mark.asyncio
async def test_second_ctrl_c_signals_interrupt_and_restores_status_row():
    controller = _controller(status_row=lambda: [("", "manual")])
    binding = _bindings(controller)[("c-c",)]
    exited: list[dict] = []

    binding.handler(_ctrl_c_event(exited))
    binding.handler(_ctrl_c_event(exited))

    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, KeyboardInterrupt)
    assert controller._active.is_set()  # not frozen
    assert exited  # app.exit was called to cycle the loop
    assert controller._exit_confirm_active is False
    assert controller._status_fragments() == [("", "manual")]


@pytest.mark.asyncio
async def test_typing_disarms_the_exit_confirmation():
    controller = _controller(status_row=lambda: [("", "manual")])
    binding = _bindings(controller)[("c-c",)]
    binding.handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    controller._buffer.insert_text("still here")

    assert controller._exit_confirm_active is False
    assert controller._status_fragments() == [("", "manual")]
    # The next Ctrl+C is a first press again: it must not exit.
    exited: list[dict] = []
    binding.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is False
    assert not exited


@pytest.mark.asyncio
async def test_exit_confirmation_expires_after_the_timeout(monkeypatch):
    monkeypatch.setattr(input_app_module, "EXIT_CONFIRM_TIMEOUT", 0.01)
    controller = _controller(status_row=lambda: [("", "manual")])
    binding = _bindings(controller)[("c-c",)]
    binding.handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    await asyncio.sleep(0.05)

    assert controller._exit_confirm_active is False
    assert controller._status_fragments() == [("", "manual")]
    # Expired means expired: the next press only re-arms.
    exited: list[dict] = []
    binding.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is False
    assert not exited


@pytest.mark.asyncio
async def test_escape_only_cancels_the_exit_confirmation():
    # Esc is the cancel key: while the confirmation is armed it must not also
    # retract a queued line or request a stop.
    controller = _controller()
    controller._submit("queued work")
    _bindings(controller)[("c-c",)].handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    _bindings(controller)[("escape",)].handler(
        SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None, is_running=False))
    )

    assert controller._exit_confirm_active is False
    assert controller.pending() == ["queued work"]  # nothing retracted
    assert not controller.stop_event.is_set()  # no stop requested


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [("c-l",), ("escape",), ("s-tab",)])
async def test_other_keys_disarm_the_exit_confirmation(key):
    # Any deliberate keystroke says "I'm still here" — not just typed text, so
    # clearing the input or hitting Esc must not leave the exit press armed.
    controller = _controller()
    ctrl_c = _bindings(controller)[("c-c",)]
    ctrl_c.handler(_ctrl_c_event())
    assert controller._exit_confirm_active is True

    _bindings(controller)[key].handler(
        SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None, is_running=False))
    )

    assert controller._exit_confirm_active is False
    exited: list[dict] = []
    ctrl_c.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is False  # a first press again
    assert not exited


@pytest.mark.asyncio
async def test_failed_paste_still_disarms_the_exit_confirmation(monkeypatch):
    # A paste that inserts nothing never reaches on_text_changed, so the key
    # handler itself has to disarm.
    controller = _controller()
    _patch_clipboard(monkeypatch, ClipboardContent(kind="empty"))
    _bindings(controller)[("c-c",)].handler(_ctrl_c_event())

    await _bindings(controller)[("c-v",)].handler(
        SimpleNamespace(app=SimpleNamespace(invalidate=lambda: None))
    )

    assert controller._buffer.text == ""  # nothing pasted
    assert controller._exit_confirm_active is False


def test_idle_ctrl_d_still_exits_on_the_first_press():
    # The two-press rule is Ctrl+C only; Ctrl+D keeps bash EOF semantics.
    controller = _controller()
    exited: list[dict] = []
    _bindings(controller)[("c-d",)].handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-d")],
            app=SimpleNamespace(exit=lambda **kw: exited.append(kw), invalidate=lambda: None),
        )
    )
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, EOFError)
    assert exited


@pytest.mark.asyncio
async def test_ctrl_c_during_turn_requests_stop_instead_of_interrupt():
    turn_active = {"value": True}
    controller = ReplInputController(
        status_row=lambda: [],
        exec_region=lambda: [],
        cycle_approval_mode=lambda: None,
        is_turn_active=lambda: turn_active["value"],
    )
    controller._buffer.text = "half typed"
    binding = _bindings(controller)[("c-c",)]

    def _fail_exit(**_kw):
        raise AssertionError("Ctrl+C during a turn must not exit the prompt app")

    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-c")],
            app=SimpleNamespace(exit=_fail_exit, invalidate=lambda: None),
        )
    )

    assert controller.stop_event.is_set()
    assert controller._interrupt_pending is False
    assert controller._buffer.text == "half typed"  # typed-ahead input survives

    # Idle again: Ctrl+C falls back to the two-press interrupt path.
    turn_active["value"] = False
    exited: list[dict] = []
    binding.handler(_ctrl_c_event(exited))
    binding.handler(_ctrl_c_event(exited))
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, KeyboardInterrupt)
    assert exited


def test_ctrl_d_during_turn_keeps_eof_semantics():
    controller = ReplInputController(
        status_row=lambda: [],
        exec_region=lambda: [],
        cycle_approval_mode=lambda: None,
        is_turn_active=lambda: True,
    )
    binding = _bindings(controller)[("c-d",)]
    exited: list[dict] = []
    binding.handler(
        SimpleNamespace(
            key_sequence=[SimpleNamespace(key="c-d")],
            app=SimpleNamespace(exit=lambda **kw: exited.append(kw), invalidate=lambda: None),
        )
    )
    assert not controller.stop_event.is_set()
    assert controller._interrupt_pending is True
    assert isinstance(controller._interrupt, EOFError)
    assert exited


def test_bottom_toolbar_has_no_execution_status_when_idle():
    frontend = TerminalAdapter(PolicySet())
    v2_display.reset_display()
    text = "".join(fragment for _style, fragment in frontend._bottom_toolbar())
    assert "Esc stop" not in text
    assert "trust" not in text


@pytest.mark.asyncio
async def test_wait_for_stop_signal_without_controller_blocks():
    frontend = TerminalAdapter(PolicySet())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)


@pytest.mark.asyncio
async def test_turn_tick_flushes_deferred_markdown_before_invalidating(monkeypatch):
    frontend = TerminalAdapter(PolicySet())
    calls: list[str] = []

    class FakeController:
        def invalidate(self):
            calls.append("invalidate")

    display = v2_display.get_display()
    monkeypatch.setattr(display, "flush_deferred_markdown", lambda: calls.append("flush"))
    frontend._controller = FakeController()
    frontend._turn_active = True

    await asyncio.wait_for(_run_one_tick(frontend), timeout=1)

    assert calls == ["flush", "invalidate"]


@pytest.mark.asyncio
async def test_turn_tick_skips_extra_invalidate_after_transcript_flush(monkeypatch):
    frontend = TerminalAdapter(PolicySet())
    calls: list[str] = []

    class FakeController:
        def invalidate(self):
            calls.append("invalidate")

    display = v2_display.get_display()
    monkeypatch.setattr(display, "flush_deferred_markdown", lambda: calls.append("flush") or True)
    frontend._controller = FakeController()
    frontend._turn_active = True

    await asyncio.wait_for(_run_one_tick(frontend), timeout=1)

    assert calls == ["flush"]


async def _run_one_tick(frontend: TerminalAdapter) -> None:
    task = asyncio.create_task(frontend._turn_tick())
    await asyncio.sleep(0)
    frontend._turn_active = False
    await task


class _TtyStdin:
    def isatty(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_esc_after_begin_turn_is_honored(monkeypatch):
    # An Esc landing between _begin_turn() and wait_for_stop_signal() must stop.
    monkeypatch.setattr("austere.tui.adapter.sys.stdin", _TtyStdin())
    frontend = TerminalAdapter(PolicySet())
    frontend._controller = _controller()
    frontend._begin_turn()
    try:
        frontend._controller.stop_event.set()  # Esc right after submitting
        signal = await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=1)
        assert signal.reason
        assert frontend._turn_outcome == "stopped"
    finally:
        frontend._end_turn()


@pytest.mark.asyncio
async def test_idle_esc_is_discarded_at_turn_start(monkeypatch):
    # An Esc pressed while idle (before the turn) must NOT auto-stop the next turn.
    monkeypatch.setattr("austere.tui.adapter.sys.stdin", _TtyStdin())
    frontend = TerminalAdapter(PolicySet())
    frontend._controller = _controller()
    frontend._controller.stop_event.set()  # stale idle Esc
    frontend._begin_turn()  # clears it
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(frontend.wait_for_stop_signal(), timeout=0.05)
    finally:
        frontend._end_turn()


def test_exec_region_adds_gap_after_blankless_tool_line(recording_console):
    """紧凑工具行(无尾随空行)之后,spinner 自带一行前导空行。"""
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.transcript_gap_before_tool(compact=True)  # 模拟一条紧凑工具行落盘
    try:
        fragments = frontend._exec_region()
        assert fragments[0] == ("", "\n")  # leading blank row
        assert "Esc stop" in "".join(fragment for _style, fragment in fragments)
    finally:
        display.reset()


def test_exec_region_no_double_gap_after_flushed_blank(recording_console):
    """流收尾已真打过空行(tail 清零)时,spinner 不再叠加空行。"""
    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.reset()  # tail == "" : transcript ends on a real blank
    fragments = frontend._exec_region()
    assert fragments and fragments[0] != ("", "\n")


def test_exec_region_no_double_gap_before_read_batch_after_stream(recording_console):
    """流式正文收尾后,read batch overlay 上方不叠加第二行空行。

    streaming hide() 已给 scrollback 留了一行真实空行(tail=""),此时 spinner
    虽是 thinking,但 overlay 才是紧贴 transcript 的顶行,前导空行只由 owes 决定。
    """
    from austere.tui.display import ReadBatchView

    frontend = TerminalAdapter(PolicySet())
    frontend._turn_active = True
    frontend._turn_started = 0.0
    display = v2_display.get_display()
    display.reset()  # tail == "" : transcript ends on a real blank
    display.show_thinking()  # spinner kind == "thinking"
    display.show_read_batch(ReadBatchView(summary=(("file", 1),), recent=("read foo.py",)))
    try:
        assert display.owes_transcript_gap() is False
        fragments = frontend._exec_region()
        assert fragments and fragments[0] != ("", "\n")  # no stacked blank
    finally:
        display.reset()


def test_user_echo_marks_blankless_transcript_end(recording_console):
    from austere.tui.renderer import print_user_message

    display = v2_display.get_display()
    display.reset()
    print_user_message("检查一下")
    assert display.owes_transcript_gap() is True


# ---------------------------------------------------------------------------
# background wake display surface


def test_supports_background_wake_requires_running_controller():
    frontend = TerminalAdapter(PolicySet())
    assert frontend.supports_background_wake is False

    frontend._controller = SimpleNamespace(running=False)
    assert frontend.supports_background_wake is False
    frontend._controller = SimpleNamespace(running=True)
    assert frontend.supports_background_wake is True


def test_wake_turn_display_pairs_turn_boundary_and_clears_stale_esc(recording_console):
    frontend = TerminalAdapter(PolicySet())
    stop_event = asyncio.Event()
    stop_event.set()  # stale Esc pressed while idle
    frontend._controller = SimpleNamespace(
        running=True, stop_event=stop_event, invalidate=lambda: None
    )

    frontend.begin_wake_turn_display()

    assert frontend._turn_active is True
    # The stale idle Esc must not insta-stop the wake turn.
    assert not stop_event.is_set()

    frontend.end_wake_turn_display()
    assert frontend._turn_active is False


def test_background_task_notified_event_renders_wake_bubble(recording_console):
    from austere.core.runtime.event import Event, EventKind

    frontend = TerminalAdapter(PolicySet())
    frontend.on_event(
        Event(
            run_id="run-1",
            step_id="",
            node_id="",
            kind=EventKind.BACKGROUND_TASK_NOTIFIED,
            payload={"tasks": [{"task_id": "abc", "command": "sleep 5", "exit_code": 0}]},
        )
    )

    printed = recording_console.export_text()
    assert printed.startswith("●")
    assert "abc" in printed
    assert "sleep 5" in printed
    assert "exit 0" in printed

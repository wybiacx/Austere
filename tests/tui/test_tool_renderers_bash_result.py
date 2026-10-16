from __future__ import annotations

import string
from dataclasses import replace
from io import StringIO

import pytest
from rich.cells import cell_len
from rich.console import Console

from austere.tui.blocks import ClampedOutput
from austere.tui.blocks.clamp import COMMAND_MAX_WIDTH
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_tool_renderers import _render_to_text, _syntax_blocks


@pytest.mark.parametrize("details", [False, True])
@pytest.mark.parametrize("panel_width", [90, 140])
def test_bash_colored_panel_obeys_output_width(details, panel_width, monkeypatch):
    from rich.panel import Panel
    from rich.text import Text

    from austere.tui.console import OutputMargin
    from austere.tui.transcript.model import TranscriptBlock
    from austere.tui.transcript.render import render_block

    monkeypatch.delenv("NO_COLOR", raising=False)
    output = StringIO()
    Console(file=output, width=panel_width, force_terminal=True, color_system="truecolor").print(
        Panel(
            "[green]PASS[/green]  [yellow]RUNNING[/yellow]  [cyan]INFO[/cyan]  " + "preview " * 10,
            title="TUI preview",
            border_style="cyan",
            padding=(0, 1),
        )
    )
    raw = output.getvalue()
    visible = Text.from_ansi(raw).plain.splitlines()
    assert len(visible) == (4 if panel_width == 90 else 3)
    renderer = get_renderer("bash")
    ctx = ToolRenderContext("bash", status="ok", result_text=raw, arguments={"command": "preview"})
    body = renderer.render_result(ctx)
    if details:
        body = replace(renderer.render_details(ctx), ready=True, chunks=(raw,))
    rows = render_block(TranscriptBlock(1, 0, (OutputMargin(body, 2),), {}), 152)[2:]
    text_rows = ["".join(value for _, value in row)[6:] for row in rows]
    assert all(cell_len(row) <= COMMAND_MAX_WIDTH for row in text_rows)
    if panel_width <= COMMAND_MAX_WIDTH:
        assert text_rows == visible
    elif details:
        assert len(text_rows) == 6  # Each of the three source rows wraps once.
        assert "".join(text_rows) == "".join(visible)
    else:
        assert len(text_rows) == 5  # Four preview rows and one omitted-line notice.
        assert "more line" in text_rows[-1]
    assert any("ansigreen" in style or "#008000" in style for row in rows for style, _ in row)


@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize("width", [80, 200])
def test_bash_output_width_preserves_head_and_preview_direction(recording_console, exit_code, width):
    from austere.tui.console import OutputMargin
    from austere.tui.transcript.model import TranscriptBlock
    from austere.tui.transcript.render import render_block

    explanation = "H" * 130
    content = "BEGIN" + "x" * 600 + "END"
    ctx = ToolRenderContext(
        "bash",
        status="ok",
        arguments={"command": "printf test", "explanation": explanation},
        result_text=f"{content}\n[exit code: {exit_code}]",
    )
    body = get_renderer("bash").render_result(ctx)
    rows = render_block(TranscriptBlock(1, 0, (OutputMargin(body, 2),), {}), width)
    text_rows = ["".join(value for _, value in row) for row in rows]
    start = next(index for index, row in enumerate(text_rows) if "⎿" in row)
    output = text_rows[start:]
    assert all(cell_len(row[6:]) <= min(COMMAND_MAX_WIDTH, width - 8) for row in output)
    assert len(output) <= 5
    if width == 200:
        assert explanation in text_rows[0]  # The head does not inherit the cap.
    if exit_code:
        assert "END" in "".join(output) and "BEGIN" not in "".join(output)
    else:
        assert "BEGIN" in "".join(output) and "END" not in "".join(output)


def test_run_bash_result_extracts_exit_code(recording_console):
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="hello\n[exit code: 0]",
        arguments={"command": "echo hello"},
    )
    rendered = get_renderer("run_bash").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "exit 0" in out
    assert "hello" in out


def test_run_bash_result_truncates_from_the_tail_keeping_the_head(recording_console):
    # A SUCCESSFUL command leads with its subject, so the preview keeps the
    # first lines and reports the omitted remainder in a footer below them.
    body = "\n".join(f"output line {i}" for i in range(20))
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text=f"{body}\n[exit code: 0]",
        arguments={"command": "make test"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "output line 0" in out
    assert "output line 19" not in out
    assert "16 more lines" in out
    # The footer sits BELOW the kept lines, not above them.
    assert out.index("output line 3") < out.index("16 more lines")


def test_run_bash_failure_keeps_the_tail_so_the_diagnosis_survives(recording_console):
    # A FAILING command is read for its diagnosis, and _format_output appends
    # stderr after stdout — so the preview must fold from the HEAD instead, or
    # a red block would show nothing but the command's banner.
    body = "\n".join(
        ["=== test session starts ===", "platform darwin", *[f"tests/foo_{i}.py ." for i in range(20)]]
        + ["E   AssertionError: expected 4 got 5", "[stderr]", "RuntimeError: teardown exploded"]
    )
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text=f"{body}\n[exit code: 1]",
        arguments={"command": "uv run pytest"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "RuntimeError: teardown exploded" in out
    assert "E   AssertionError: expected 4 got 5" in out
    assert "=== test session starts ===" not in out
    # The notice LEADS here — what was dropped is above the kept lines.
    assert "21 earlier lines omitted" in out
    assert out.index("21 earlier lines omitted") < out.index("RuntimeError")


def test_run_bash_failure_short_output_is_not_folded(recording_console):
    # Under the budget nothing folds, in either direction.
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="boom\n[stderr]\nnot found\n[exit code: 127]",
        arguments={"command": "nope"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "boom" in out
    assert "not found" in out
    assert "omitted" not in out
    assert "more lines" not in out


def test_run_bash_result_clamps_a_single_long_line_to_the_visual_budget(recording_console):
    # A 1000-char line must not blow the block open: the clamp counts VISUAL
    # lines, crops the last one with a …, and reports nothing as omitted
    # (every line had something on screen).
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="x" * 1000 + "\n[exit code: 0]",
        arguments={"command": "curl api"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    # head + command + 4 wrapped body lines.
    assert len([line for line in out.splitlines() if line.strip()]) == 6
    assert "…" in out
    assert "more lines" not in out


def test_run_bash_failure_clamps_a_single_long_line_from_the_tail(recording_console):
    # The visual-line clamp works in the tail direction too, and the … marks
    # the cut on the dropped side — the START of the line here, not the end.
    #
    # The cell the marker occupies must be taken from that same side. Cropping
    # the other end instead deletes a character the NEXT visible line continues
    # from, so the kept lines silently stop joining up — which a repeated-
    # character body cannot expose. Hence the varying sequence below.
    recording_console.width = 40
    seq = "".join(string.ascii_letters[index % 52] for index in range(400))
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text=f"{seq}\n[exit code: 1]",
        arguments={"command": "curl api"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    body = [line.strip() for line in out.splitlines() if line.strip()][2:]
    assert len(body) == 4
    # Marker leads the first body line (after the ⎿ connector); the last line
    # ends on real content, since the drop happened above.
    assert body[0].startswith(f"{GLYPHS['sub_item']} …")
    assert "…" not in body[-1]
    # Nothing was swallowed at the cut: what is on screen is a contiguous run.
    assert "".join(body).removeprefix(f"{GLYPHS['sub_item']} ").replace("…", "") in seq


def test_clamped_output_renders_on_a_themeless_console():
    # An embedder can render our renderables on its own bare Console without
    # the Austere theme (the singleton hook itself now requires AustereConsole).
    # Resolving the body's named style must fall back there instead of raising
    # MissingStyle — and the lookup runs on every render, not just the ones
    # that actually crop.
    console = Console(file=StringIO(), width=20, force_terminal=False)
    console.print(ClampedOutput("x" * 100, max_lines=2, style="danger", tail=True))
    console.print(ClampedOutput("short", max_lines=2, style="body"))


def test_run_bash_clamp_ellipsis_inherits_the_body_style(recording_console):
    # A … in some other colour would read as unrelated to the line it crops;
    # the marker carries the body's own style.
    #
    # 断言拿同一次渲染里的正文片段作基准，而不是钉住某个 token 名：正文的颜色是
    # 会被裁决改的（D28 就把失败正文从 danger 改回了 body），而「标记与正文同貌」
    # 是不随裁决变的那一半。
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="z" * 1000 + "\n[exit code: 1]",
        arguments={"command": "curl api"},
    )
    segments = [
        segment
        for line in recording_console.render_lines(get_renderer("run_bash").render_result(ctx), pad=False)
        for segment in line
    ]
    markers = [segment for segment in segments if segment.text == "…"]
    body = [segment for segment in segments if segment.text and segment.text.strip("z") == ""]
    assert markers and body
    assert all(segment.style == body[0].style for segment in markers)


def test_run_bash_command_is_plain_text_not_syntax_highlighted(recording_console):
    # The transcript command reads as one plain string — no syntax lexer (only
    # the approval panel highlights). The call block carries the command.
    ctx = ToolRenderContext(name="bash", arguments={"command": "grep -rn foo ."})
    rendered = get_renderer("bash").render_call(ctx)
    assert _syntax_blocks(rendered) == []
    out = _render_to_text(recording_console, rendered)
    assert "grep -rn foo ." in out


def test_run_bash_long_command_clamps_to_two_lines_with_ellipsis(recording_console):
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="bash",
        status="ok",
        result_text="ok\n[exit code: 0]",
        arguments={"command": "uv run pytest " + "tests/tui/test_events.py " * 6},
    )
    out = _render_to_text(recording_console, get_renderer("bash").render_merged_result(ctx))
    lines = out.splitlines()
    head_index = next(i for i, line in enumerate(lines) if "Bash" in line)
    branch_index = next(i for i, line in enumerate(lines) if "⎿" in line)
    command_lines = [line for line in lines[head_index + 1 : branch_index] if line.strip()]
    # At most two visual command lines, the last cropped with a … marker.
    assert len(command_lines) == 2
    assert command_lines[-1].rstrip().endswith("…")


def test_run_bash_result_hangs_output_under_branch_no_left_rule(recording_console):
    # The merged block reads as command → ⎿ output: no │ left rail, no blank
    # line between head and command, output hangs under a single ⎿ connector.
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="line a\nline b\n[exit code: 0]",
        arguments={"command": "echo hi"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    lines = out.splitlines()
    assert "│" not in out
    # Head, then the command directly below (no intervening blank line).
    assert "RunBash" in lines[0]
    assert lines[1].strip() == "echo hi"
    # Output block hangs under exactly one ⎿; continuation lines carry none.
    branch_lines = [line for line in lines if "⎿" in line]
    assert len(branch_lines) == 1
    assert "line b" in out


def test_run_bash_non_zero_marks_error(recording_console):
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="boom\n[exit code: 1]",
        arguments={"command": "false"},
    )
    rendered = get_renderer("run_bash").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "exit 1" in out
    # A non-zero exit is loud: it reads as "error", never "ok" (the tool-level
    # status is "ok" but the command failed).
    assert "RunBash · error" in out
    assert "RunBash · ok" not in out


def test_run_bash_success_with_no_output_renders_head_and_command(recording_console):
    # The merged result block is the ONLY place the command reaches the
    # transcript (the call block is held and dropped), so a quiet success
    # still renders head + command — just no output section.
    ctx = ToolRenderContext(name="run_bash", status="ok", result_text="[exit code: 0]", arguments={"command": "rm x"})
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "RunBash" in out
    assert "exit 0" in out
    assert "rm x" in out


def test_run_bash_result_places_exit_code_on_the_command_head(recording_console):
    # Merged block grammar: `RunBash · <desc> · exit N`, command
    # and output tail below under one rule.
    ctx = ToolRenderContext(
        name="run_bash",
        status="ok",
        result_text="done\n[exit code: 0]",
        arguments={"command": "make", "timeout": 600, "explanation": "build"},
    )
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    head_line = next(line for line in out.splitlines() if "RunBash" in line)
    assert "RunBash · build · exit 0" in head_line
    assert "timeout=" not in out
    lines = out.splitlines()
    head_index = lines.index(head_line)
    body = "\n".join(lines[head_index + 1 :])
    assert "make" in body
    assert "done" in body
    # Output follows the command inside the same block, exit only on the head.
    assert body.index("make") < body.index("done")
    assert "exit 0" not in body


@pytest.mark.parametrize("name", ["bash", "run_bash", "shell"])
def test_background_start_does_not_display_startup_as_command_duration(recording_console, name):
    ctx = ToolRenderContext(
        name=name,
        status="ok",
        result_text="[started background task 'task-1']",
        arguments={"command": "server", "timeout": 300, "run_in_background": True},
    )
    rendered = get_renderer(name).render_merged_result(ctx, duration_ms=912)
    out = _render_to_text(recording_console, rendered)
    assert "912ms" not in out
    assert "timeout=" not in out
    assert "started background task" in out


def test_bash_output_companion_caps_head_lines_keeping_status(recording_console):
    # Background task output leads with a `status:` line, so the companion keeps
    # the HEAD few lines (short like the execution tail) — status stays visible.
    body = "status: running\noutput:\n" + "\n".join(f"line {i}" for i in range(20))
    ctx = ToolRenderContext(name="bash_output", status="ok", result_text=body, arguments={"task_id": "abc123"})
    out = _render_to_text(recording_console, get_renderer("bash_output").render_result(ctx))
    lines = [line for line in out.splitlines() if line.strip()]
    # Head + ⎿ branch capped at 4 output lines + a "more lines" footer.
    assert "⎿ status: running" in out
    assert "line 0" in out
    assert "line 1" in out
    assert "line 2" not in out  # 4-line cap: status, output:, line 0, line 1
    assert "more lines" in out
    assert "│" not in out
    # head + 4 body lines + footer = 6 rows.
    assert len(lines) == 6


def test_run_bash_failure_with_no_output_still_shows_head(recording_console):
    # A failure is never swallowed, even with no output body.
    ctx = ToolRenderContext(name="run_bash", status="ok", result_text="[exit code: 1]", arguments={"command": "false"})
    out = _render_to_text(recording_console, get_renderer("run_bash").render_result(ctx))
    assert "RunBash · error · exit 1" in out

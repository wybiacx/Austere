from __future__ import annotations

from io import StringIO

import pytest

from austere.app.views import SubagentNoticeTask
from austere.tui.console import create_console
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer
from austere.tui.tools.renderers.subagent import (
    _EXPLORE_ERROR_PREVIEW_LINES,
    render_subagent_notice,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def _explore_ctx(**overrides) -> ToolRenderContext:
    payload = {
        "name": "explore",
        "arguments": {
            "task": "map every path-validation site in the repo",
            "expected_output": "anchors",
            "task_summary": "摸清 filesystem 的路径处理",
        },
        "status": "ok",
        "result_text": "core/paths.py:42 resolves workspace-relative paths",
        "display_metadata": {
            "subagent": {
                "model": "mini-model",
                "steps": 9,
                "tool_calls": 3,
                "duration_ms": 41500,
                "usage": {"total_tokens": 120000, "cache_hit_rate": 0.8},
            }
        },
    }
    payload.update(overrides)
    return ToolRenderContext(**payload)


def test_explore_is_a_merged_block_like_bash():
    renderer = get_renderer("explore")
    assert renderer.merged_execution
    assert renderer.result_supersedes_call


def test_explore_result_is_one_head_carrying_the_summary(recording_console):
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx()))
    assert [line.strip() for line in out.splitlines()] == [
        "Explore · 摸清 filesystem 的路径处理 · 3 tools · 41s",
        "⎿ completed",
    ]
    assert GLYPHS["sub_item"] not in out.splitlines()[0]
    assert "map every path-validation site" not in out


def test_explore_result_surfaces_only_calls_and_duration(recording_console):
    ctx = _explore_ctx(arguments={"task": "map it", "task_summary": "paths"})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "3 tools" in out and "41s" in out
    for hidden in ("mini-model", "9 steps", "120,000 tokens", "cache 80%", "core/paths.py:42"):
        assert hidden not in out


def test_explore_cost_falls_back_to_call_duration(recording_console):
    ctx = _explore_ctx(status="error", result_text="subagent failed", display_metadata={})
    renderer = get_renderer("explore")
    out = _render_to_text(recording_console, renderer.render_merged_result(ctx, duration_ms=90_000))
    assert "1m 30s" in out


@pytest.mark.parametrize("status", ["partial", "timeout", "error"])
@pytest.mark.parametrize("background", [False, True])
def test_explore_failure_uses_structured_reason_without_partial_findings(recording_console, status, background):
    meta = {"status": status, "failure_reason": "budget exhausted", "tool_calls": 0, "duration_ms": 1000}
    if background:
        rendered = render_subagent_notice(
            SubagentNoticeTask("abc", status, "austere://subagent/abc.md", "paths", "partial findings", meta)
        )
    else:
        ctx = _explore_ctx(
            status="timeout" if status == "timeout" else "error",
            result_text="partial findings",
            display_metadata={"subagent": meta},
        )
        assert not get_renderer("explore").execution_ok(ctx)
        rendered = get_renderer("explore").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    label = {"partial": "partial", "timeout": "timed out", "error": "failed"}[status]
    assert out.splitlines()[0].endswith(" · 0 tools · 1s")
    assert out.splitlines()[1].strip() == f"⎿ {label} · budget exhausted"
    assert label not in out.splitlines()[0]
    assert "partial findings" not in out
    assert "austere://" not in out


@pytest.mark.parametrize("width", [40, 200])
@pytest.mark.parametrize(
    "status, label", [("completed", "completed"), ("partial", "partial"), ("error", "failed"), ("timeout", "timed out")]
)
def test_explore_sync_and_background_status_always_start_on_a_new_line(recording_console, width, status, label):
    recording_console.width = width
    meta = {"status": status, "failure_reason": "budget reached", "tool_calls": 3, "duration_ms": 41000}
    ctx = _explore_ctx(
        arguments={"task_summary": "路径处理"},
        status="ok" if status == "completed" else status,
        result_text="hidden findings",
        display_metadata={"subagent": meta},
    )
    sync = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    notice = SubagentNoticeTask("abc", status, "austere://subagent/abc.md", "路径处理", "hidden findings", meta)
    background = _render_to_text(recording_console, render_subagent_notice(notice))
    assert sync == background
    lines = sync.splitlines()
    branch = next(index for index, line in enumerate(lines) if "⎿" in line)
    assert branch > 0
    assert lines[branch].strip().startswith(f"⎿ {label}")
    assert label not in "\n".join(lines[:branch])
    assert "hidden findings" not in sync


def test_explore_old_failure_keeps_only_first_nonempty_line(recording_console):
    reason = "[subagent did not finish: graph exceeded max_auto_steps=6]"
    ctx = _explore_ctx(status="error", result_text=f"\n{reason}\npartial findings\n- anchor", display_metadata={})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert reason in out
    assert "partial findings" not in out and "anchor" not in out


def test_explore_ok_result_reads_as_success():
    assert get_renderer("explore").execution_ok(_explore_ctx())


def test_explore_merged_result_hides_but_preserves_answer_uri(recording_console):
    ctx = _explore_ctx()
    uri = "austere://subagent/aaaabbbbcccc.md"
    ctx.display_metadata["subagent"]["uri"] = uri
    renderer = get_renderer("explore")
    assert renderer.is_merged_execution(ctx)
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert uri not in out and "core/paths.py:42" not in out
    assert ctx.display_metadata["subagent"]["uri"] == uri
    assert "core/paths.py:42" in ctx.result_text


@pytest.mark.parametrize(
    "answer",
    [
        "\n".join(f"- finding {i}" for i in range(30)),
        "**Open questions**\n\n- `paths.py:88` is unverified",
        "intro line\n```python\nline_0 = 0",
        "",
    ],
)
def test_explore_answer_never_enters_transcript(recording_console, answer):
    ctx = _explore_ctx(result_text=answer)
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert [line.strip() for line in out.splitlines()] == [
        "Explore · 摸清 filesystem 的路径处理 · 3 tools · 41s",
        "⎿ completed",
    ]
    assert ctx.result_text == answer


def test_explore_failure_cap_counts_visual_lines():
    console = create_console(file=StringIO(), width=40, force_terminal=False, record=True, highlight=False)
    ctx = _explore_ctx(
        status="error", display_metadata={"subagent": {"failure_reason": " ".join(f"word{i}" for i in range(400))}}
    )
    console.print(get_renderer("explore").render_result(ctx))
    out = console.export_text()
    lines = out.splitlines()
    branch = next(index for index, line in enumerate(lines) if GLYPHS["sub_item"] in line)
    assert len(lines) - branch <= _EXPLORE_ERROR_PREVIEW_LINES + 1
    assert "word399" not in out
    assert "…" in out


def test_explore_result_without_metadata_hides_answer(recording_console):
    ctx = _explore_ctx(display_metadata={}, result_text="answer only")
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert [line.strip() for line in out.splitlines()] == ["Explore · 摸清 filesystem 的路径处理", "⎿ completed"]


def test_explore_empty_failure_keeps_status_without_inventing_reason(recording_console):
    ctx = _explore_ctx(status="error", display_metadata={}, result_text="")
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert [line.strip() for line in out.splitlines()] == ["Explore · 摸清 filesystem 的路径处理", "⎿ failed"]


def test_explore_block_has_no_task_line_at_all(recording_console):
    ctx = _explore_ctx(arguments={"task": " ".join(f"constraint{i}" for i in range(80)), "task_summary": "摸清"})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert len(out.strip().splitlines()) == 2
    assert out.splitlines()[1].strip() == "⎿ completed"
    assert "constraint0" not in out


def test_explore_label_falls_back_to_the_task_for_pre_summary_runs(recording_console):
    ctx = _explore_ctx(arguments={"task": "map every path-validation site\nignored second line"})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "Explore · map every path-validation site" in out.splitlines()[0]
    assert "ignored second line" not in out
    long_task = _explore_ctx(arguments={"task": " ".join(f"constraint{i}" for i in range(80))})
    assert len(get_renderer("explore")._label(long_task)) == 120
    assert get_renderer("explore")._label(long_task).endswith("…")


def test_explore_degraded_call_block_carries_the_summary(recording_console):
    out = _render_to_text(recording_console, get_renderer("explore").render_call(_explore_ctx()))
    assert "Explore · 摸清 filesystem 的路径处理" in out


def _spawn_ctx(**overrides) -> ToolRenderContext:
    return _explore_ctx(
        result_text="[subagent task ab12cd34 started in background]",
        display_metadata={"subagent_background": {"task_id": "ab12cd34", "task": "map path handling"}},
        **overrides,
    )


def test_explore_background_spawn_is_a_single_head_line(recording_console):
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_spawn_ctx()))
    assert len([line for line in out.splitlines() if line.strip()]) == 1
    assert "Explore · 摸清 filesystem 的路径处理 · task ab12cd34 · background" in out
    assert "started in background" not in out


def test_explore_background_spawn_carries_a_bullet_in_the_tool_hue():
    renderer = get_renderer("explore")
    assert renderer.result_bullet_style(_spawn_ctx()) == "tool"
    assert renderer.result_bullet_style(_spawn_ctx(status="error")) == "danger"
    assert renderer.result_bullet_style(_explore_ctx()) == "success"
    assert renderer.result_bullet_style(_explore_ctx(status="timeout")) == "danger"


def test_live_context_line_is_renderer_owned():
    bash_ctx = ToolRenderContext(name="bash", arguments={"command": "uv run pytest"})
    assert get_renderer("bash").live_context_line(bash_ctx) == "uv run pytest"
    output_ctx = ToolRenderContext(name="bash_output", arguments={"task_id": "bg-3"})
    assert get_renderer("bash_output").live_context_line(output_ctx) == "bg-3"
    assert get_renderer("read_file").live_context_line(ToolRenderContext(name="read_file")) == ""
    assert get_renderer("explore").live_context_line(_explore_ctx()) == ""
    assert get_renderer("explore").live_head_suffix(_explore_ctx()) == "摸清 filesystem 的路径处理"
    assert get_renderer("bash").live_head_suffix(bash_ctx) == ""

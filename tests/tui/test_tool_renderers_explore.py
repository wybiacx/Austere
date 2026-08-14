from __future__ import annotations

from io import StringIO

from austere.tui.console import create_console
from austere.tui.theme import GLYPHS
from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
)
from austere.tui.tools.renderers.subagent import _EXPLORE_RESULT_PREVIEW_LINES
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
    # One block for the whole delegation: the call block is held through the run
    # and superseded at completion, so the transcript never grows two heads.
    renderer = get_renderer("explore")
    assert renderer.merged_execution
    assert renderer.result_supersedes_call


def test_explore_result_is_one_head_carrying_the_summary(recording_console):
    ctx = _explore_ctx()
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    lines = out.splitlines()
    # bash grammar: one head — tool name then the model's summary, the same slot
    # bash gives its explanation — and the answer under a ⎿. Never the │ rail
    # (that one belongs to args / code / diffs).
    assert out.count("Explore") == 1
    assert "Explore · 摸清 filesystem 的路径处理" in lines[0]
    assert GLYPHS["sub_item"] in out
    assert GLYPHS["left_rule"] not in out
    # The task is spec prose written for the subagent; it has no display slot.
    assert "map every path-validation site" not in out


def test_explore_result_surfaces_subagent_cost(recording_console):
    # Short summary on purpose: the head is a wrapping Text in the transcript,
    # and this test is about the cost segments, not about where a long label
    # pushes them onto a second line.
    ctx = _explore_ctx(arguments={"task": "map it", "task_summary": "paths"})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    # the delegation cost line: model, steps, tools, tokens, cache, duration
    assert "mini-model" in out
    assert "9 steps" in out
    assert "3 tools" in out
    assert "120,000 tokens" in out
    assert "cache 80%" in out
    # Turn-scale elapsed format (the turn marker's), not `41.5s` / raw ms.
    assert "41s" in out
    assert "core/paths.py:42" in out


def test_explore_cost_falls_back_to_call_duration(recording_console):
    # A spawn that died before producing an outcome carries no metering; the
    # call's own wall time still prices the delegation.
    ctx = _explore_ctx(status="error", result_text="subagent failed", display_metadata={})
    renderer = get_renderer("explore")
    out = _render_to_text(recording_console, renderer.render_merged_result(ctx, duration_ms=90_000))
    assert "1m 30s" in out


def test_explore_error_result_keeps_cost_and_leads_with_the_reason(recording_console):
    reason = "[subagent did not finish: graph exceeded max_auto_steps=6]"
    ctx = _explore_ctx(
        status="error",
        result_text="\n".join([reason, "partial findings", *(f"- anchor {i}" for i in range(30))]),
        display_metadata={"subagent": {"model": "mini-model", "steps": 6, "usage": {}}},
    )
    renderer = get_renderer("explore")
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert "mini-model" in out
    # Head-first truncation: a partial reflux LEADS with its reason, unlike a
    # failed command whose diagnosis trails.
    assert reason in out
    assert not renderer.execution_ok(ctx)


def test_explore_ok_result_reads_as_success():
    assert get_renderer("explore").execution_ok(_explore_ctx())


def test_explore_merged_result_appends_answer_uri(recording_console):
    # 同步落盘的答案 URI 独占一行、缀在结论正文之后——与后台完成通知的
    # URI 行同款式;无 uri 键(未落盘/旧回放)则整行缺席。
    ctx = _explore_ctx()
    ctx.display_metadata["subagent"]["uri"] = "austere://subagent/aaaabbbbcccc.md"
    renderer = get_renderer("explore")
    assert renderer.is_merged_execution(ctx)
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    assert lines[-1] == "austere://subagent/aaaabbbbcccc.md"
    assert "core/paths.py:42" in out

    without = _render_to_text(recording_console, renderer.render_result(_explore_ctx()))
    assert "austere://" not in without


def test_explore_long_answer_is_capped_with_a_footer(recording_console):
    answer = "\n".join(f"- finding {i}" for i in range(30))
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx(result_text=answer)))
    assert "- finding 0" in out
    assert "- finding 29" not in out
    assert "more line(s)" in out


def test_explore_answer_renders_as_markdown(recording_console):
    # The conclusion is subagent-authored prose (anchors, an Open questions
    # section), not machine output — the markup renders instead of leaking.
    ctx = _explore_ctx(result_text="**Open questions**\n\n- `paths.py:88` is unverified")
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "Open questions" in out
    assert "**" not in out
    assert "`" not in out


def test_explore_cap_counts_wrapped_lines_not_source_lines():
    # One long paragraph is a SINGLE source line that wraps to dozens on a
    # narrow terminal — counting source lines would let it through uncapped.
    console = create_console(file=StringIO(), width=40, force_terminal=False, record=True, highlight=False)
    ctx = _explore_ctx(result_text=" ".join(f"word{i}" for i in range(400)))
    console.print(get_renderer("explore").render_result(ctx))
    out = console.export_text()
    lines = out.splitlines()
    branch = next(index for index, line in enumerate(lines) if GLYPHS["sub_item"] in line)
    # The conclusion body: the capped lines plus the one footer, nothing more.
    assert len(lines) - branch == _EXPLORE_RESULT_PREVIEW_LINES + 1
    assert "more line(s)" in out


def test_explore_cap_survives_an_unclosed_code_fence(recording_console):
    # Rendering before counting means the markup is never sliced, so a fence
    # that the cap cuts through cannot swallow the lines above it.
    answer = "\n".join(["intro line", "```python", *(f"line_{i} = {i}" for i in range(20))])
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx(result_text=answer)))
    assert "intro line" in out
    assert "line_0 = 0" in out
    assert "more line(s)" in out


def test_explore_result_without_metadata_stays_plain(recording_console):
    ctx = _explore_ctx(display_metadata={}, result_text="answer only")
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "answer only" in out
    assert "mini-model" not in out


def test_explore_empty_answer_keeps_the_head(recording_console):
    out = _render_to_text(recording_console, get_renderer("explore").render_result(_explore_ctx(result_text="")))
    assert "Explore · 摸清 filesystem 的路径处理" in out
    assert GLYPHS["sub_item"] not in out


def test_explore_block_has_no_task_line_at_all(recording_console):
    # The conclusion hangs directly off the head: there is no identifier line
    # between them the way bash has its command, so nothing for the live box to
    # reflow against on the live→committed handoff.
    ctx = _explore_ctx(arguments={"task": " ".join(f"constraint{i}" for i in range(80)), "task_summary": "摸清"})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    lines = out.splitlines()
    branch = next(index for index, line in enumerate(lines) if GLYPHS["sub_item"] in line)
    assert branch == 1  # head, then the conclusion branch
    assert "constraint0" not in out


def test_explore_label_falls_back_to_the_task_for_pre_summary_runs(recording_console):
    # Replaying a run saved before task_summary existed: its arguments carry no
    # summary, and the task no longer renders either — without the fallback the
    # historical block would not say a word about what it explored.
    ctx = _explore_ctx(arguments={"task": "map every path-validation site\nignored second line"})
    out = _render_to_text(recording_console, get_renderer("explore").render_result(ctx))
    assert "Explore · map every path-validation site" in out.splitlines()[0]
    assert "ignored second line" not in out

    # A task's first line is often the whole spec, and the committed head is a
    # wrapping Text — so the fallback takes the same cap the registry gives the
    # label it hands the panel, instead of wrapping into a paragraph.
    long_task = _explore_ctx(arguments={"task": " ".join(f"constraint{i}" for i in range(80))})
    assert len(get_renderer("explore")._label(long_task)) == 120
    assert get_renderer("explore")._label(long_task).endswith("…")


def test_explore_degraded_call_block_carries_the_summary(recording_console):
    # Only reached on denial / crash flush; the merged completion supersedes it.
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
    # The promise prose in the result text is model-facing; the reader gets the
    # conclusion later as the completion-notice block.
    assert "started in background" not in out


def test_explore_background_spawn_carries_a_bullet_in_the_tool_hue():
    # The DEFAULT explore path in the tty CLI. Every other explore block gets a
    # ● from the events layer; without one here this block alone would sit 2
    # columns left of its neighbors. It is in flight, not finished — so the
    # machine-view tool hue, never the success green.
    renderer = get_renderer("explore")
    assert renderer.result_bullet_style(_spawn_ctx()) == "tool"
    assert renderer.result_bullet_style(_spawn_ctx(status="error")) == "danger"
    # A completed delegation keeps the ordinary success/failure signal.
    assert renderer.result_bullet_style(_explore_ctx()) == "success"
    assert renderer.result_bullet_style(_explore_ctx(status="timeout")) == "danger"


def test_live_context_line_is_renderer_owned():
    # The live output box's identifier line: command for execution tools, task
    # id for the background companions.
    bash_ctx = ToolRenderContext(name="bash", arguments={"command": "uv run pytest"})
    assert get_renderer("bash").live_context_line(bash_ctx) == "uv run pytest"
    output_ctx = ToolRenderContext(name="bash_output", arguments={"task_id": "bg-3"})
    assert get_renderer("bash_output").live_context_line(output_ctx) == "bg-3"
    assert get_renderer("read_file").live_context_line(ToolRenderContext(name="read_file")) == ""
    # explore has none: its committed block has no identifier line either, so a
    # live one would vanish at completion. Its head suffix carries the summary,
    # the same slot bash fills with its explanation.
    assert get_renderer("explore").live_context_line(_explore_ctx()) == ""
    assert get_renderer("explore").live_head_suffix(_explore_ctx()) == "摸清 filesystem 的路径处理"
    assert get_renderer("bash").live_head_suffix(bash_ctx) == ""

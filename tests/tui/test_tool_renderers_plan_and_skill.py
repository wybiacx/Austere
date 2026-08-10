from __future__ import annotations

from austere.core.tools.contracts.preview import ToolPreview
from austere.tui.layout import display_tool_name
from austere.tui.tool_renderers import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def test_skill_call_and_result_are_single_lines(recording_console):
    call_ctx = ToolRenderContext(name="skill", arguments={"name": "code-review"})
    out_call = _render_to_text(recording_console, get_renderer("skill").render_call(call_ctx))
    assert "Skill · code-review" in out_call

    result_ctx = ToolRenderContext(
        name="skill",
        arguments={"name": "code-review"},
        status="ok",
        result_text="# Code Review\n\nStep 1\nStep 2",
    )
    # Loading a skill succeeds silently — the call block already recorded it.
    assert get_renderer("skill").render_result(result_ctx) is None


def test_skill_error_shows_hint(recording_console):
    ctx = ToolRenderContext(
        name="skill",
        arguments={"name": "nope"},
        status="error",
        result_text="unknown skill 'nope'.\nHint: available skills: code-review",
    )
    out = _render_to_text(recording_console, get_renderer("skill").render_result(ctx))
    assert "unknown skill" in out
    assert "Hint" in out


def test_enter_plan_mode_call_shows_task_and_ok_prints_head_and_task_branch(recording_console):
    call_ctx = ToolRenderContext(name="enter_plan_mode", arguments={"task": "重构 TUI 渲染层\n并保持兼容"})
    out_call = _render_to_text(recording_console, get_renderer("enter_plan_mode").render_call(call_ctx))
    assert "EnterPlanMode · 重构 TUI 渲染层 并保持兼容" in out_call

    ok_ctx = ToolRenderContext(
        name="enter_plan_mode",
        arguments={"task": "重构 TUI 渲染层"},
        status="ok",
        result_text="Entered plan mode.",
    )
    renderer = get_renderer("enter_plan_mode")
    out_ok = _render_to_text(recording_console, renderer.render_result(ok_ctx))
    # The ok block is a head + the task hung under a ⎿ branch — no marker line,
    # and a green ● (added by the events layer) via result_bullet_style.
    assert "EnterPlanMode" in out_ok
    assert "⎿ 重构 TUI 渲染层" in out_ok
    assert "entering plan mode" not in out_ok
    assert renderer.result_bullet_style(ok_ctx) == "success"


def test_exit_plan_mode_renders_head_approval_detail_and_results(recording_console):
    renderer = get_renderer("exit_plan_mode")
    plan = "# Plan\n\n1. Read config\n2. Call API"
    preview = ToolPreview(tool="exit_plan_mode", path="/runs/run_1/plan/plan.md", kind="create", content=plan)
    call_ctx = ToolRenderContext(name="exit_plan_mode", arguments={}, preview=preview)

    out_call = _render_to_text(recording_console, renderer.render_call(call_ctx))
    assert "ExitPlanMode" in out_call
    assert "plan ready for review" in out_call
    assert "Call API" not in out_call  # never dump the plan body in the call block

    # The plan travels through the plan file: the approval detail renders the
    # preview content and names the real path for out-of-band review/editing.
    out_detail = _render_to_text(recording_console, renderer.render_approval_detail(call_ctx))
    assert "Read config" in out_detail
    assert "Call API" in out_detail
    assert "/runs/run_1/plan/plan.md" in out_detail
    # The title text has no embedded bullet: the approval panel supplies ● in
    # the far-left gutter so the head and detail keep one shared alignment.
    out_title = _render_to_text(recording_console, renderer.render_approval_title(call_ctx))
    assert "ExitPlanMode · plan review · austere://plans/plan.md" in out_title
    assert "●" not in out_title
    assert "⎿" not in out_title
    assert renderer.approval_title_bullet_style(call_ctx) == "approval.head"
    # No preview → head without the URI tail (the approval flow still shows it).
    no_preview = _render_to_text(
        recording_console, renderer.render_approval_title(ToolRenderContext(name="exit_plan_mode", arguments={}))
    )
    assert "ExitPlanMode · plan review" in no_preview
    assert "●" not in no_preview
    assert "austere://" not in no_preview

    ok = _render_to_text(
        recording_console,
        renderer.render_result(ToolRenderContext(name="exit_plan_mode", status="ok", result_text="approved")),
    )
    assert "plan approved" in ok

    # With display_metadata["plan_document"] (the approved plan itself) the
    # result renders the plan — on the auto-approval path no panel ever showed
    # it, so this is the user's only view of what was approved. After a human
    # approval, events suppression collapses this to one line instead.
    ok_with_plan = _render_to_text(
        recording_console,
        renderer.render_result(
            ToolRenderContext(
                name="exit_plan_mode",
                status="ok",
                result_text="The approved plan is saved at austere://plans/plan-fix.md — begin",
                display_metadata={"plan_document": plan},
            )
        ),
    )
    assert "plan approved" in ok_with_plan
    assert "austere://plans/plan-fix.md" in ok_with_plan
    assert "Read config" in ok_with_plan
    assert "Call API" in ok_with_plan

    denied = _render_to_text(
        recording_console,
        renderer.render_result(
            ToolRenderContext(name="exit_plan_mode", status="denied", result_text="Feedback from user: revise")
        ),
    )
    assert "denied" in denied


def test_exit_plan_mode_approval_detail_without_preview_warns(recording_console):
    renderer = get_renderer("exit_plan_mode")

    missing = _render_to_text(
        recording_console,
        renderer.render_approval_detail(ToolRenderContext(name="exit_plan_mode", arguments={})),
    )
    assert "preview unavailable" in missing

    error_preview = ToolPreview(
        tool="exit_plan_mode",
        path="/runs/run_1/plan/plan.md",
        kind="error",
        error="no plan file has been written",
    )
    empty = _render_to_text(
        recording_console,
        renderer.render_approval_detail(ToolRenderContext(name="exit_plan_mode", arguments={}, preview=error_preview)),
    )
    assert "no plan file has been written" in empty


def test_write_plan_and_update_plan_render_one_status_line(recording_console):
    diff = (
        "--- austere://plans/plan-fix.md (before)\n"
        "+++ austere://plans/plan-fix.md (after)\n"
        "@@ -1,1 +1,1 @@\n"
        "-Plan v1\n"
        "+Plan v2"
    )
    for name in ("write_plan", "update_plan"):
        renderer = get_renderer(name)
        out_call = _render_to_text(recording_console, renderer.render_call(ToolRenderContext(name=name)))
        assert display_tool_name(name) in out_call
        assert "austere://plans/" in out_call

        # Drafting succeeds silently: the call block named the file and the
        # review surface is the exit approval panel. The revision diff still
        # rides display_diff into persistence, but is not rendered here.
        assert (
            renderer.render_result(
                ToolRenderContext(
                    name=name,
                    status="ok",
                    result_text="updated austere://plans/plan-fix.md (1 replacement)",
                    display_diff=diff,
                )
            )
            is None
        )

        out_err = _render_to_text(
            recording_console,
            renderer.render_result(
                ToolRenderContext(name=name, status="error", result_text="old_string not found")
            ),
        )
        assert "not found" in out_err

    named_call = _render_to_text(
        recording_console,
        get_renderer("write_plan").render_call(
            ToolRenderContext(name="write_plan", arguments={"name": "plan-fix.md"})
        ),
    )
    assert "plan-fix.md" in named_call


def test_enter_plan_mode_denied_renders_reason(recording_console):
    ctx = ToolRenderContext(
        name="enter_plan_mode",
        arguments={"task": "重构"},
        status="denied",
        result_text="Plan entry is not available right now.",
    )
    out = _render_to_text(recording_console, get_renderer("enter_plan_mode").render_result(ctx))
    assert "EnterPlanMode" in out
    assert "denied" in out
    assert "not available" in out

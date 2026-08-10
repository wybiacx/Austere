from __future__ import annotations

from austere.tui.tool_renderers import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def test_task_tools_are_silent_on_ok_and_loud_on_error(recording_console):
    ok_ctx = ToolRenderContext(name="task_create", status="ok", result_text="Created task 1: A")
    assert get_renderer("task_create").render_result(ok_ctx) is None
    assert get_renderer("task_create").suppress_call is True

    error_ctx = ToolRenderContext(name="task_update", status="error", result_text="Error: unknown task id 99")
    out = _render_to_text(recording_console, get_renderer("task_update").render_result(error_ctx))
    assert "TaskUpdate" in out
    assert "unknown task id 99" in out


def test_ask_user_question_hangs_qa_under_one_branch_with_success_bullet(recording_console):
    renderer = get_renderer("ask_user_question")
    assert renderer.suppress_call is True

    ctx = ToolRenderContext(
        name="ask_user_question",
        status="ok",
        arguments={
            "questions": [
                {"id": "q1", "question": "选哪类算法？"},
                {"id": "q2", "question": "具体算法？"},
            ]
        },
        result_text=(
            "User answered the questions:\n"
            "- q1: 多目标算法（如 SPEA2、NSGA-III、IBEA）\n"
            "- q2: SPEA2（强度帕累托进化算法，经典多目标算法）"
        ),
    )
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    # A ● bullet (green) leads the head; the far-left glyph itself is applied by
    # the events layer, so here we assert the style hook.
    assert renderer.result_bullet_style(ctx) == "success"
    assert "AskUserQuestion" in out
    # Every question title is paired with its answer …
    assert "选哪类算法？：多目标算法" in out.replace("\n", "").replace(" ", "")
    assert "具体算法？：SPEA2" in out.replace("\n", "").replace(" ", "")
    # … under a SINGLE ⎿ connector (continuation lines just indent).
    assert out.count("⎿") == 1
    assert "User answered the questions" not in out
    assert "- q1" not in out
    assert "│" not in out  # branch (⎿), never a left rail


def test_ask_user_question_falls_back_to_id_without_arguments(recording_console):
    ctx = ToolRenderContext(
        name="ask_user_question",
        status="ok",
        result_text="User answered the questions:\n- risk: Low",
    )
    out = _render_to_text(recording_console, get_renderer("ask_user_question").render_result(ctx))
    # No question titles available → the id stands in, still under one ⎿ branch.
    assert out.count("⎿") == 1
    assert "risk：Low" in out.replace("\n", "").replace(" ", "")


def test_ask_user_question_denied_renders_head_and_reason_branch(recording_console):
    renderer = get_renderer("ask_user_question")
    ctx = ToolRenderContext(
        name="ask_user_question",
        status="denied",
        result_text="User did not answer tool 'ask_user_question'. Feedback from user: user question canceled",
    )
    denied = renderer.render_denied(ctx)
    assert denied is not None
    out = _render_to_text(recording_console, denied)
    # Same block shape as success — an "AskUserQuestion" head with the reason on
    # its own ⎿ line (the red ● bullet is applied by the events layer).
    assert "AskUserQuestion" in out
    assert out.count("⎿") == 1
    assert "user question canceled" in out
    # Generic tools keep the one-line denial (no custom block).
    assert get_renderer("read_file").render_denied(ctx) is None


def test_ask_user_question_without_parseable_answers_says_answered(recording_console):
    ctx = ToolRenderContext(name="ask_user_question", status="ok", result_text="User answered the questions.")
    out = _render_to_text(recording_console, get_renderer("ask_user_question").render_result(ctx))
    assert "AskUserQuestion · answered" in out


def test_ask_user_question_error_still_renders(recording_console):
    renderer = get_renderer("ask_user_question")
    ctx = ToolRenderContext(
        name="ask_user_question",
        status="error",
        result_text="ask_user_question requires answers supplied by the frontend.",
    )
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert "ask_user_question" in out
    assert "requires answers" in out
    assert renderer.result_bullet_style(ctx) == "danger"

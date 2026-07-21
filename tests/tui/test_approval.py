"""TerminalAdapter.request_tool_approval — panel rendering, choice → ToolApprovalResult.

Auto-approval is now a policy concern handled by ToolExecutor; see
test_executor / test_policy for that path.
"""

from __future__ import annotations

import pytest

from austere.app.views import CheckpointRow, CheckpointsView, RunRow, RunsView
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.flow.policy import ApprovalMode, PolicySet
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.providers import RiskLevel
from austere.tui import adapter as v2_adapter
from austere.tui.adapter import TerminalAdapter


def _frontend(remember_bash_prefix_callback=None) -> TerminalAdapter:
    return TerminalAdapter(PolicySet(), remember_bash_prefix_callback=remember_bash_prefix_callback)


def _invocation(tool_name: str = "run_bash", arguments=None) -> ToolInvocation:
    return ToolInvocation(
        tool_name=tool_name,
        arguments=arguments or {"command": "echo hi"},
        run_id="run-1",
        node_id="tools",
    )


class _TtyStdin:
    def isatty(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_approve_choice_returns_approved(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = choices
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    result = await _frontend().request_tool_approval(_invocation())
    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert [value for value, _label in captured["choices"]] == ["approve", "cancel_to_human"]
    assert captured["choices"][0][1] == "approve · execute the tool"
    assert captured["choices"][1][1] == "cancel · return to user"


@pytest.mark.asyncio
async def test_update_file_approve_registers_result_diff_suppression(recording_console, monkeypatch):
    calls = []

    async def fake_select(self, title, choices, default_index=0, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(
        v2_adapter,
        "suppress_next_write_result_detail",
        lambda tool_name, arguments: calls.append((tool_name, arguments)),
    )

    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    result = await _frontend().request_tool_approval(_invocation("update_file", arguments))

    assert result.approved is True
    assert calls == [("update_file", arguments)]


@pytest.mark.asyncio
async def test_bash_approval_shows_accept_remember_and_cancel(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("bash", {"command": "uv run pytest", "prefix": "uv run"})
    )

    assert result.approved is True
    assert captured["title"] == "select an action"
    assert [value for value, _label in captured["choices"]] == ["approve", "remember", "cancel_to_human"]
    assert captured["choices"][0][1] == "accept · run once"
    assert captured["choices"][1][1] == "remember · allow `uv run …` without asking"
    assert captured["choices"][2][1] == "cancel · return to user"


@pytest.mark.asyncio
async def test_bash_approval_hides_remember_for_spoofed_prefix(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = choices
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("bash", {"command": "rm -rf .", "prefix": "uv run pytest"})
    )

    assert result.approved is True
    assert [value for value, _label in captured["choices"]] == ["approve", "cancel_to_human"]


@pytest.mark.asyncio
async def test_bash_approval_shows_remember_for_compound_command_with_matching_prefix(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = choices
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("bash", {"command": "uv run pytest | tail -20", "prefix": "uv run pytest"})
    )

    assert result.approved is True
    assert [value for value, _label in captured["choices"]] == ["approve", "remember", "cancel_to_human"]
    assert captured["choices"][1][1] == "remember · allow `uv run …` without asking"


@pytest.mark.asyncio
async def test_bash_approval_remember_writes_prefix_and_approves(recording_console, monkeypatch):
    remembered = []
    messages = []

    async def fake_select(self, title, choices, default_index=0, **kw):
        return "remember"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.TerminalAdapter, "print_info", lambda self, message: messages.append(message))

    frontend = _frontend(lambda inv: remembered.append(inv.arguments["command"]) or "uv run *")
    result = await frontend.request_tool_approval(_invocation("bash", {"command": "uv run pytest"}))

    assert remembered == ["uv run pytest"]
    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert messages == ["remembered bash approval prefix: uv run"]


@pytest.mark.asyncio
async def test_bash_approval_cancel_returns_to_human(recording_console, monkeypatch):
    async def fake_select(self, title, choices, default_index=0, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend(lambda _inv: "uv run *").request_tool_approval(
        _invocation("shell", {"command": "uv run pytest"})
    )

    assert result.approved is False
    assert result.continue_batch is False
    assert result.continue_graph is True
    assert result.reason == BASH_APPROVAL_CANCEL_REASON


@pytest.mark.asyncio
async def test_run_selection_uses_latest_top_run_as_default(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        captured["default_index"] = default_index
        captured["kwargs"] = kw
        return "newer-run"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    view = RunsView(
        runs=(
            RunRow(
                run_id="newer-run",
                graph_name="react",
                status="incomplete",
                current_node="llm",
                updated_at=2,
                summary="newer",
            ),
            RunRow(
                run_id="older-run",
                graph_name="react",
                status="waiting",
                current_node="human",
                updated_at=1,
                summary="older",
            ),
        )
    )

    result = await _frontend().select_run(view)

    assert result == "newer-run"
    assert captured["title"] == "select run to load/resume"
    assert [value for value, _label in captured["choices"]] == ["newer-run", "older-run"]
    assert captured["choices"][0][1].startswith("newer-ru · incomplete · ")
    assert captured["choices"][0][1].endswith(" · newer")
    assert "node=" not in captured["choices"][0][1]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False
    assert captured["kwargs"]["page_size"] == 5


@pytest.mark.asyncio
async def test_checkpoint_selection_uses_numbered_values(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        captured["default_index"] = default_index
        captured["kwargs"] = kw
        return "2"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    view = CheckpointsView(
        checkpoints=(
            CheckpointRow(checkpoint_id="000002-new", created_at=2, summary="new", label="new label"),
            CheckpointRow(checkpoint_id="000001-old", created_at=1, summary="old", label="old label"),
        )
    )

    result = await _frontend().select_checkpoint(view)

    assert result == "000001-old"
    assert captured["title"] == "select rollback point"
    assert captured["choices"] == [("1", "new label"), ("2", "old label")]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selected", "expected"),
    [
        ("1", "conversation"),
        ("2", "all"),
        ("3", None),
        (None, None),
    ],
)
async def test_rollback_scope_selection(recording_console, monkeypatch, selected, expected):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["title"] = title
        captured["choices"] = choices
        captured["default_index"] = default_index
        captured["kwargs"] = kw
        return selected

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    result = await _frontend().select_rollback_scope()

    assert result == expected
    assert captured["title"] == "select rollback scope"
    assert [value for value, _label in captured["choices"]] == ["1", "2", "3"]
    assert captured["default_index"] == 0
    assert captured["kwargs"]["allow_approval_mode_cycle"] is False


@pytest.mark.asyncio
async def test_cancel_choice_returns_to_human(recording_console, monkeypatch):
    calls = []

    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(
        v2_adapter,
        "suppress_next_write_result_detail",
        lambda tool_name, arguments: calls.append((tool_name, arguments)),
    )
    result = await _frontend().request_tool_approval(
        _invocation("update_file", {"file_path": "x.py", "old_string": "old", "new_string": "new"})
    )
    assert result.approved is False
    assert result.continue_batch is False
    assert result.continue_graph is True
    assert result.reason == BASH_APPROVAL_CANCEL_REASON
    assert calls == []


@pytest.mark.asyncio
async def test_escape_cancel_choice_returns_to_human(recording_console, monkeypatch):
    calls = []

    async def fake_select(self, *a, **kw):
        return None

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(
        v2_adapter,
        "suppress_next_write_result_detail",
        lambda tool_name, arguments: calls.append((tool_name, arguments)),
    )
    result = await _frontend().request_tool_approval(
        _invocation("update_file", {"file_path": "x.py", "old_string": "old", "new_string": "new"})
    )
    assert result.approved is False
    assert result.continue_batch is False
    assert result.continue_graph is True
    assert result.reason == BASH_APPROVAL_CANCEL_REASON
    assert calls == []


@pytest.mark.asyncio
async def test_exit_plan_mode_approve_returns_approved(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = choices
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    frontend = _frontend()
    result = await frontend.request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert [value for value, _label in captured["choices"]] == [
        "approve",
        "approve_fs_auto",
        "feedback",
        "cancel_to_human",
    ]
    # The stay-in-plan-mode consequence is spelled out on the cancel label.
    labels = dict(captured["choices"])
    assert "stay in plan mode" in labels["cancel_to_human"]
    assert frontend.policy.approval_mode is ApprovalMode.MANUAL
    title_line = next(
        line for line in recording_console.export_text().splitlines() if "ExitPlanMode · plan review" in line
    )
    assert title_line.startswith("● ExitPlanMode")


@pytest.mark.asyncio
async def test_exit_plan_mode_approve_fs_auto_switches_approval_mode(recording_console, monkeypatch):
    async def fake_select(self, title, choices, default_index=0, **kw):
        return "approve_fs_auto"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    frontend = _frontend()
    result = await frontend.request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert frontend.policy.approval_mode is ApprovalMode.FS_AUTO


@pytest.mark.asyncio
async def test_exit_plan_mode_revise_collects_feedback(recording_console, monkeypatch):
    select_calls = []

    async def fake_select(self, title, choices, default_index=0, **kw):
        select_calls.append(title)
        return "feedback"

    async def fake_read(self, label="you", **kw):
        return "  add retry logic  "

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", fake_read)
    result = await _frontend().request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is False
    assert result.feedback == "add retry logic"
    assert result.continue_batch is False
    assert result.continue_graph is True
    assert len(select_calls) == 1


@pytest.mark.asyncio
async def test_exit_plan_mode_empty_feedback_returns_to_menu(recording_console, monkeypatch):
    # An empty (or EOF-canceled) feedback prompt must never deny the plan with
    # nothing actionable for the model: the menu is shown again instead.
    reads = iter([EOFError(), "", "  split into two phases  "])
    select_calls = []

    async def fake_select(self, title, choices, default_index=0, **kw):
        select_calls.append(title)
        return "feedback"

    async def fake_read(self, label="you", **kw):
        value = next(reads)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", fake_read)
    result = await _frontend().request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is False
    assert result.feedback == "split into two phases"
    # EOF and empty feedback each re-presented the menu before the real input.
    assert len(select_calls) == 3


@pytest.mark.asyncio
async def test_exit_plan_mode_return_to_user_uses_cancel_sentinel(recording_console, monkeypatch):
    async def fake_select(self, title, choices, default_index=0, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    result = await _frontend().request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is False
    assert result.continue_batch is False
    assert result.continue_graph is True
    assert result.reason == BASH_APPROVAL_CANCEL_REASON


def _decision_bullet_triplet(console):
    for seg in console._record_buffer:
        if seg.text.strip() == "●" and seg.style is not None and seg.style.color is not None:
            return seg.style.color.triplet
    return None


def test_exit_plan_mode_feedback_drops_held_call_block_without_trace(recording_console):
    # Revising the plan (feedback) is not a cancel: the held call block is
    # dropped so no `ExitPlanMode · … · canceled` line lands before the retry.
    from rich.text import Text

    import austere.tui.events as v2_events
    from austere.tui.tool_renderers import ToolRenderContext

    v2_events._defer_call_block(ToolRenderContext(name=EXIT_PLAN_MODE_TOOL, arguments={}))
    v2_adapter._print_approval_decision(
        _invocation(EXIT_PLAN_MODE_TOOL, {}),
        Text(),
        approved=False,
        revising=True,
        panel_in_scrollback=True,
    )
    assert recording_console.export_text().strip() == ""
    # The held block was consumed, so a later flush finds nothing.
    assert v2_events.flush_deferred_tool_call() is False


def test_exit_plan_mode_cancel_flushes_call_head_with_red_bullet(recording_console):
    from rich.text import Text

    import austere.tui.events as v2_events
    from austere.tui.theme import PALETTE
    from austere.tui.tool_renderers import ToolRenderContext

    v2_events._defer_call_block(ToolRenderContext(name=EXIT_PLAN_MODE_TOOL, arguments={}))
    v2_adapter._print_approval_decision(
        _invocation(EXIT_PLAN_MODE_TOOL, {}),
        Text(),
        approved=False,
        revising=False,
        panel_in_scrollback=True,
    )
    out = recording_console.export_text(clear=False)
    # The cancel commits the held call head tagged "canceled", led by a red ●.
    assert "ExitPlanMode · plan ready for review · canceled" in out
    assert _decision_bullet_triplet(recording_console).hex == PALETTE["danger"]


@pytest.mark.asyncio
async def test_user_question_single_choice_returns_structured_answer(recording_console, monkeypatch):
    captured = {}

    async def fake_wizard(self, specs):
        captured["specs"] = specs
        return [(["low"], "")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk level?",
                        "mode": "single",
                        "options": [
                            {"id": "low", "label": "Low risk"},
                            {"id": "fast", "label": "Fast"},
                        ],
                    }
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["risk"]["mode"] == "single"
    assert result.answers["risk"]["selected"] == ["low"]
    assert result.answers["risk"]["custom"] == ""
    assert result.answers["risk"]["text"] == "Low risk"
    # The wizard runs live and erases itself: nothing about the menu, the
    # options, or the chosen answer is committed to scrollback.
    assert recording_console.export_text() == ""
    # The spec handed to the wizard keeps the multiple flag and raw options.
    assert captured["specs"][0]["multiple"] is False
    assert captured["specs"][0]["options"][0]["id"] == "low"


@pytest.mark.asyncio
async def test_user_question_compact_single_choice_returns_structured_answer(monkeypatch):
    async def fake_wizard(self, specs):
        # The compact form is normalized to positional ids "1"/"2".
        assert [option["id"] for option in specs[0]["options"]] == ["1", "2"]
        return [(["1"], "")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {"questions": [{"text": "Risk level?", "choices": ["Low risk", "Fast"]}]},
        )
    )

    assert result.answered is True
    assert result.answers["q1"]["selected"] == ["1"]
    assert result.answers["q1"]["text"] == "Low risk"


@pytest.mark.asyncio
async def test_user_question_multiple_choice_and_custom_returns_structured_answer(monkeypatch):
    async def fake_wizard(self, specs):
        assert specs[0]["multiple"] is True
        return [(["unit"], "also run smoke tests")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "verify",
                        "question": "Verification?",
                        "mode": "multiple",
                        "options": [
                            {"id": "unit", "label": "Unit tests"},
                            {"id": "integration", "label": "Integration tests"},
                        ],
                    }
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["verify"]["mode"] == "multiple"
    assert result.answers["verify"]["selected"] == ["unit"]
    assert result.answers["verify"]["custom"] == "also run smoke tests"
    assert result.answers["verify"]["text"] == "Unit tests；自定义：also run smoke tests"


@pytest.mark.asyncio
async def test_user_question_answers_are_keyed_by_question_id(monkeypatch):
    async def fake_wizard(self, specs):
        return [(["a"], ""), (["b"], "")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "first",
                        "question": "First?",
                        "mode": "single",
                        "options": [{"id": "a", "label": "A"}, {"id": "a2", "label": "A2"}],
                    },
                    {
                        "id": "second",
                        "question": "Second?",
                        "mode": "single",
                        "options": [{"id": "b", "label": "B"}, {"id": "b2", "label": "B2"}],
                    },
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["first"]["selected"] == ["a"]
    assert result.answers["second"]["selected"] == ["b"]


@pytest.mark.asyncio
async def test_user_question_non_tty_uses_line_fallback(monkeypatch):
    class _NoTty:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(v2_adapter.sys, "stdin", _NoTty())
    replies = iter(["2", "1"])

    async def fake_read(self, label="", **kwargs):
        return next(replies)

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", fake_read)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                    },
                    {
                        "id": "verify",
                        "question": "Verify?",
                        "mode": "multiple",
                        "options": [{"id": "unit", "label": "Unit"}, {"id": "integ", "label": "Integ"}],
                    },
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["risk"]["selected"] == ["fast"]
    assert result.answers["verify"]["selected"] == ["unit"]


@pytest.mark.asyncio
async def test_user_question_non_tty_single_select_custom_excludes_option(monkeypatch):
    class _NoTty:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(v2_adapter.sys, "stdin", _NoTty())
    # "1 3" = preset option 1 AND the custom row (index 3); then the custom text.
    replies = iter(["1 3", "my own view"])

    async def fake_read(self, label="", **kwargs):
        return next(replies)

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", fake_read)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                    }
                ]
            },
        )
    )

    assert result.answered is True
    # Single-select stays mutually exclusive: the custom answer wins, the preset
    # option is dropped — the model never gets two answers for one question.
    assert result.answers["risk"]["selected"] == []
    assert result.answers["risk"]["custom"] == "my own view"
    assert result.answers["risk"]["text"] == "自定义：my own view"


@pytest.mark.asyncio
async def test_user_question_cancel_returns_unanswered(monkeypatch):
    async def fake_wizard(self, specs):
        return None

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk level?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                    }
                ]
            },
        )
    )

    assert result.answered is False
    assert result.continue_graph is False


@pytest.mark.asyncio
async def test_update_file_approval_includes_diff(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={"file_path": "x.py", "old_string": "foo", "new_string": "bar"},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    assert "Update · x.py" in out
    assert "x.py" in out
    assert "foo" in out
    assert "bar" in out


@pytest.mark.asyncio
async def test_write_file_approval_title_includes_path(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)

    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "dfs.c", "content": "int main(void) { return 0; }"},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    assert "Write · dfs.c" in out
    assert "int main" in out
    # Left-rule grammar uses "│" as the rail; a panel would add corners. Guard
    # the corners + horizontal rules, not the bare vertical (now the rail glyph).
    assert "╭" not in out
    assert "╰" not in out
    # Head + left-rule grammar, no full-width horizontal rules.
    assert "──" not in out
    lines = out.splitlines()
    title_index = next(index for index, line in enumerate(lines) if line.strip().startswith("Write · dfs.c"))
    # A blank line separates the head from the left-ruled body.
    assert lines[title_index + 1].strip() == ""
    assert lines[title_index + 2].strip() == "│ new file"


@pytest.mark.asyncio
async def test_approval_prefers_display_arguments_without_mutating_invocation(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    raw_path = "/tmp/runs/run_1/tool_outputs/bash-output.txt"
    display_path = "austere://tool-output/bash-output.txt"
    arguments = {"file_path": raw_path, "content": "body"}
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments=arguments,
        run_id="run-1",
        node_id="tools",
    )
    frontend = TerminalAdapter(
        PolicySet(),
        display_path_mapper=lambda path: display_path if path == raw_path else None,
    )

    await frontend.request_tool_approval(invocation)

    out = recording_console.export_text()
    assert display_path in out
    assert raw_path not in out
    assert invocation.arguments == arguments


@pytest.mark.asyncio
async def test_cycle_approval_mode_updates_policy():
    frontend = _frontend()
    assert frontend.approval_mode_label() == "manual"

    assert frontend.cycle_approval_mode() == "fs auto"
    assert frontend.policy.approval_mode == ApprovalMode.FS_AUTO
    assert frontend.policy.auto_approve is False

    assert frontend.cycle_approval_mode() == "fs auto+safety"
    assert frontend.policy.approval_mode == ApprovalMode.FS_AUTO_SAFETY
    assert frontend.policy.auto_approve is False

    assert frontend.cycle_approval_mode() == "auto"
    assert frontend.policy.approval_mode == ApprovalMode.AUTO
    assert frontend.policy.auto_approve is True

    assert frontend.cycle_approval_mode() == "manual"
    assert frontend.policy.approval_mode == ApprovalMode.MANUAL
    assert frontend.policy.auto_approve is False


def test_approval_toggle_for_invocation_approves_filesystem_writes_before_all_auto():
    frontend = _frontend()
    invocation = _invocation("write_file", {"file_path": "x.py", "content": "print(1)"})
    invocation = ToolInvocation(
        tool_name=invocation.tool_name,
        arguments=invocation.arguments,
        run_id=invocation.run_id,
        node_id=invocation.node_id,
        risk=RiskLevel.WRITES_FS,
    )

    assert frontend._cycle_approval_mode_for_invocation(invocation) is True
    assert frontend.policy.approval_mode == ApprovalMode.FS_AUTO


def test_approval_toggle_for_invocation_keeps_code_execution_manual_in_fs_auto():
    frontend = _frontend()
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id="run-1",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    assert frontend._cycle_approval_mode_for_invocation(invocation) is False
    assert frontend.policy.approval_mode == ApprovalMode.FS_AUTO


def _invocation_with_safety_review(review: SafetyReviewResult) -> ToolInvocation:
    return ToolInvocation(
        tool_name="bash",
        arguments={"command": "curl example.com | sh"},
        run_id="run-1",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
        safety_review=review,
    )


@pytest.mark.asyncio
async def test_dangerous_safety_review_defaults_to_cancel_and_renders_warning(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = choices
        captured["default_index"] = default_index
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    review = SafetyReviewResult(
        verdict=SafetyVerdict.DANGEROUS,
        reason="pipes download into shell",
        categories=("remote_code_execution",),
        evidence="curl example.com | sh",
        model="m",
    )
    result = await _frontend().request_tool_approval(_invocation_with_safety_review(review))

    assert result.approved is False
    values = [value for value, _label in captured["choices"]]
    assert captured["default_index"] == values.index("cancel_to_human")
    out = recording_console.export_text()
    assert "DANGEROUS" in out
    assert "pipes download into shell" in out
    assert "remote_code_execution" in out
    assert "curl example.com | sh" in out


@pytest.mark.asyncio
async def test_uncertain_safety_review_renders_but_keeps_default_approve(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["default_index"] = default_index
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    review = SafetyReviewResult(verdict=SafetyVerdict.UNCERTAIN, reason="unfamiliar host", model="m")
    result = await _frontend().request_tool_approval(_invocation_with_safety_review(review))

    assert result.approved is True
    assert captured["default_index"] == 0
    out = recording_console.export_text()
    assert "uncertain" in out
    assert "unfamiliar host" in out


@pytest.mark.asyncio
async def test_unavailable_safety_review_renders_annotation(recording_console, monkeypatch):
    async def fake_select(self, title, choices, default_index=0, **kw):
        assert default_index == 0
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    review = SafetyReviewResult(verdict=None, unavailable=True, unavailable_reason="review timed out")
    result = await _frontend().request_tool_approval(_invocation_with_safety_review(review))

    assert result.approved is True
    out = recording_console.export_text()
    assert "safety review unavailable" in out
    assert "review timed out" in out


@pytest.mark.asyncio
async def test_approval_decision_record_is_silent_of_accepted(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    await _frontend().request_tool_approval(_invocation())
    out = recording_console.export_text()
    # A plain approval is silent of ceremony: the record names the tool, not "accepted".
    assert "approval · RunBash" in out
    assert "accepted" not in out


@pytest.mark.asyncio
async def test_approval_decision_record_prints_canceled(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    await _frontend().request_tool_approval(_invocation())
    out = recording_console.export_text()
    # A canceled approval commits a compact record led by a red ● (the bullet
    # conveys "canceled", so the word itself is dropped).
    assert "● approval · RunBash" in out
    assert "canceled" not in out


@pytest.mark.asyncio
async def test_web_search_cancel_commits_red_bullet_record(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    await _frontend().request_tool_approval(_invocation("web_search", {"query": "latest news"}))
    out = recording_console.export_text()
    # A canceled web_search commits its OWN head (WebSearch · "query"), led by a
    # red ● and tagged "canceled" — not a generic "approval · WebSearch" line.
    assert '● WebSearch · "latest news" · canceled' in out
    assert "approval · WebSearch" not in out


@pytest.mark.asyncio
async def test_web_search_approve_prints_no_redundant_approval_line(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    await _frontend().request_tool_approval(_invocation("web_search", {"query": "latest news"}))
    out = recording_console.export_text()
    # A plain approval of web_search is silent: the result block (printed on
    # completion) is the whole record, so no "approval · WebSearch" line.
    assert "approval · WebSearch" not in out


@pytest.mark.asyncio
async def test_approval_decision_record_carries_safety_verdict(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    review = SafetyReviewResult(verdict=SafetyVerdict.DANGEROUS, reason="pipes into shell", model="m")
    await _frontend().request_tool_approval(_invocation_with_safety_review(review))
    out = recording_console.export_text()
    # Approval is silent of "accepted", but an overridden safety verdict is loud.
    record_line = next(line for line in out.splitlines() if "approval · Bash" in line)
    assert "accepted" not in record_line
    assert "dangerous" in record_line


@pytest.mark.asyncio
async def test_tty_approval_panel_moves_to_menu_header_not_scrollback(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, **kw):
        captured["header"] = kw.get("header")
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    await _frontend().request_tool_approval(_invocation())
    out = recording_console.export_text()
    # The panel lives in the dynamic region (menu header), scrollback keeps
    # only the decision record.
    assert captured["header"] is not None
    assert "echo hi" not in out
    assert "● approval · RunBash" in out


@pytest.mark.asyncio
async def test_tty_write_approve_commits_reviewed_panel_after_decision(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "dfs.c", "content": "int main(void) { return 0; }"},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    # Accepting a write off a transient panel commits the reviewed detail to
    # scrollback; the decision record is silent of "accepted".
    assert "approval · Write" in out
    assert "accepted" not in out
    assert "Write · dfs.c" in out
    assert "int main" in out
    assert out.index("approval · Write") < out.index("Write · dfs.c")


@pytest.mark.asyncio
async def test_tty_write_cancel_does_not_commit_panel(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "dfs.c", "content": "int main(void) { return 0; }"},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    assert "● approval · Write" in out
    assert "int main" not in out


@pytest.mark.asyncio
async def test_tty_oversized_panel_falls_back_to_scrollback(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, **kw):
        captured["header"] = kw.get("header")
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())
    content = "\n".join(f"line {index}" for index in range(120))
    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": "big.txt", "content": content},
        run_id="run-1",
        node_id="tools",
    )
    await _frontend().request_tool_approval(invocation)
    out = recording_console.export_text()
    # Taller than the viewport: reviewed in scrollback (once), no dynamic header.
    assert captured["header"] is None
    assert out.count("line 119") == 1
    assert out.index("Write · big.txt") < out.index("approval · Write")


@pytest.mark.asyncio
async def test_manual_accept_merges_decision_into_deferred_call_head(recording_console, monkeypatch):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.events import on_event_v2

    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())

    args = {"command": "pwd && ls", "explanation": "验证工作目录"}
    for kind, payload in (
        (EventKind.TOOL_CALL_STARTED, {"name": "bash", "arguments": args}),
        (
            EventKind.POLICY_DECIDED,
            {"decision": "require_approval", "name": "bash", "auto_approved": False},
        ),
    ):
        on_event_v2(Event(run_id="r", step_id="s", node_id="tools", kind=kind, payload=payload))
    # Nothing reaches scrollback before the decision.
    assert recording_console.export_text() == ""

    invocation = ToolInvocation(tool_name="bash", arguments=args, run_id="r", node_id="tools")
    await _frontend().request_tool_approval(invocation)

    # Approved execution call stays held through the run — the command lives in
    # the live toolbar, nothing new reaches scrollback before completion.
    assert "Bash · " not in recording_console.export_text()
    from austere.tui.display import get_display

    tail = get_display().tool_tail()
    assert tail is not None
    assert tail.command == "pwd && ls"

    on_event_v2(
        Event(
            run_id="r",
            step_id="s",
            node_id="tools",
            kind=EventKind.TOOL_CALL_COMPLETED,
            payload={"name": "bash", "arguments": args, "status": "ok", "text": "src\n[exit code: 0]"},
        )
    )
    out = recording_console.export_text()
    head_line = next(line for line in out.splitlines() if "Bash · " in line)
    # Approval is silent: the merged head keeps the explanation, drops "accepted".
    assert "验证工作目录" in head_line
    assert "exit 0" in head_line
    assert "accepted" not in head_line
    assert "pwd && ls" in out
    assert "approval ·" not in out


@pytest.mark.asyncio
async def test_bash_approval_detail_has_no_left_rule(recording_console, monkeypatch):
    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    await _frontend().request_tool_approval(
        _invocation("bash", {"command": "wc -l data.txt", "explanation": "验证文件行数"})
    )
    out = recording_console.export_text()
    command_line = next(line for line in out.splitlines() if "wc -l data.txt" in line)
    assert "│" not in command_line
    # Head and body are separated by a blank line here too.
    lines = out.splitlines()
    title_index = next(index for index, line in enumerate(lines) if line.strip() == "Bash · 验证文件行数")
    assert lines[title_index + 1].strip() == ""


@pytest.mark.asyncio
async def test_approved_write_shows_reviewed_panel_without_duplicate_path(recording_console, monkeypatch):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.events import on_event_v2

    async def fake_select(self, *a, **kw):
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())

    args = {"file_path": "x.py", "content": "print('hi')"}

    def ev(kind, **payload):
        on_event_v2(Event(run_id="r", step_id="s", node_id="tools", kind=kind, payload=payload))

    ev(EventKind.TOOL_CALL_STARTED, name="write_file", arguments=args)
    ev(EventKind.POLICY_DECIDED, decision="require_approval", name="write_file", auto_approved=False)
    invocation = ToolInvocation(tool_name="write_file", arguments=args, run_id="r", node_id="tools")
    await _frontend().request_tool_approval(invocation)
    ev(EventKind.TOOL_CALL_COMPLETED, name="write_file", arguments=args, status="ok", text="ok")

    out = recording_console.export_text()
    # The reviewed panel is the record: the path appears once (panel title), not
    # repeated by a redundant call head, and there is no "accepted"/"ok" ceremony.
    assert out.count("Write · x.py") == 1
    assert "accepted" not in out
    assert "· ok" not in out
    assert "print('hi')" in out
    # The reviewed panel is still committed on accept (transient panel path).
    assert "print('hi')" in out


@pytest.mark.asyncio
async def test_canceled_approval_silences_following_denied_event(recording_console, monkeypatch):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.events import on_event_v2

    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(v2_adapter.sys, "stdin", _TtyStdin())

    args = {"file_path": "big.py", "content": "x = 1"}

    def ev(kind, **payload):
        on_event_v2(Event(run_id="r", step_id="s", node_id="tools", kind=kind, payload=payload))

    ev(EventKind.TOOL_CALL_STARTED, name="write_file", arguments=args)
    ev(EventKind.POLICY_DECIDED, decision="require_approval", name="write_file", auto_approved=False)
    invocation = ToolInvocation(tool_name="write_file", arguments=args, run_id="r", node_id="tools")
    await _frontend().request_tool_approval(invocation)
    ev(
        EventKind.TOOL_DENIED,
        name="write_file",
        arguments=args,
        text="User denied execution of tool 'write_file'. Reason: user canceled tool approval",
    )

    out = recording_console.export_text()
    # One line total: the canceled call head. The denied event adds nothing.
    assert "Write · big.py · canceled" in out
    assert "denied" not in out


def test_denied_without_approval_dialog_still_prints(recording_console):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.events import on_event_v2

    on_event_v2(
        Event(
            run_id="r",
            step_id="s",
            node_id="tools",
            kind=EventKind.TOOL_DENIED,
            payload={
                "name": "bash",
                "arguments": {"command": "rm -rf /"},
                "text": "User denied execution of tool 'bash'. Reason: blocked by policy",
            },
        )
    )
    out = recording_console.export_text()
    assert "Bash · denied · blocked by policy" in out

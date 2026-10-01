from __future__ import annotations

import pytest

from austere.core.tools.flow.policy import ApprovalMode
from austere.core.tools.implementations.plan_mode import EXIT_PLAN_MODE_TOOL
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.tui import adapter as v2_adapter
from austere.tui import approval as v2_approval
from austere.tui.controls.select import ChoiceLabel
from tests.helpers.tui_approval import _frontend, _invocation


@pytest.mark.asyncio
async def test_exit_plan_mode_approve_returns_approved(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = [(value, str(label)) for value, label in choices]
        assert all(isinstance(label, ChoiceLabel) for _, label in choices)
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    frontend = _frontend()
    result = await frontend.request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert [value for value, _label in captured["choices"]] == [
        "approve",
        "approve_auto_edits",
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
async def test_exit_plan_mode_approve_auto_edits_switches_approval_mode(recording_console, monkeypatch):
    async def fake_select(self, title, choices, default_index=0, **kw):
        return "approve_auto_edits"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    frontend = _frontend()
    result = await frontend.request_tool_approval(_invocation(EXIT_PLAN_MODE_TOOL, {}))

    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True
    assert frontend.policy.approval_mode is ApprovalMode.AUTO_EDITS
    # The restored status row carries the new mode: switching it leaves no
    # notice line in the transcript, only the blank before the plan record.
    assert "approval mode" not in recording_console.export_text()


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

    from austere.tui.stream import call_blocks as call_blocks_module
    from austere.tui.stream import flush_deferred_tool_call
    from austere.tui.tools import ToolRenderContext

    call_blocks_module._defer_call_block(ToolRenderContext(name=EXIT_PLAN_MODE_TOOL, arguments={}))
    v2_approval._print_approval_decision(
        _invocation(EXIT_PLAN_MODE_TOOL, {}),
        Text(),
        panel_bullet_style=None,
        approved=False,
        revising=True,
        panel_in_scrollback=True,
    )
    assert recording_console.export_text().strip() == ""
    # The held block was consumed, so a later flush finds nothing.
    assert flush_deferred_tool_call() is False


def test_exit_plan_mode_cancel_flushes_call_head_with_red_bullet(recording_console):
    from rich.text import Text

    from austere.tui.stream import call_blocks as call_blocks_module
    from austere.tui.theme import PALETTE
    from austere.tui.tools import ToolRenderContext

    call_blocks_module._defer_call_block(ToolRenderContext(name=EXIT_PLAN_MODE_TOOL, arguments={}))
    v2_approval._print_approval_decision(
        _invocation(EXIT_PLAN_MODE_TOOL, {}),
        Text(),
        panel_bullet_style=None,
        approved=False,
        revising=False,
        panel_in_scrollback=True,
    )
    out = recording_console.export_text(clear=False)
    # The cancel commits the held call head tagged "canceled", led by a red ●.
    assert "ExitPlanMode · plan ready for review · canceled" in out
    assert _decision_bullet_triplet(recording_console).hex == PALETTE["danger"]

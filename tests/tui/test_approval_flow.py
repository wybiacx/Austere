from __future__ import annotations

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import ApprovalMode
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.providers import RiskLevel
from austere.tui import adapter as v2_adapter
from austere.tui import approval as v2_approval
from austere.tui.controls.select import ChoiceLabel
from tests.helpers.tui_approval import _frontend, _invocation


@pytest.mark.asyncio
async def test_approval_action_labels_keep_non_tty_prompt_plain(monkeypatch):
    prompts = []

    async def read(self, label, **kwargs):
        prompts.append(label)
        return "a"

    monkeypatch.setattr(v2_adapter, "interactive_terminal", lambda: False)
    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", read)
    assert (
        await _frontend()._select_prompt(
            "select an action",
            [
                ("approve", ChoiceLabel("approve", "execute the tool")),
                ("cancel", ChoiceLabel("cancel", "return to user")),
            ],
        )
        == "approve"
    )
    assert prompts == ["select an action [a]approve · execute the tool [c]cancel · return to user"]


@pytest.mark.asyncio
async def test_approve_choice_returns_approved(recording_console, monkeypatch):
    captured = {}

    async def fake_select(self, title, choices, default_index=0, **kw):
        captured["choices"] = [(value, str(label)) for value, label in choices]
        assert all(isinstance(label, ChoiceLabel) for _, label in choices)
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
        v2_approval,
        "suppress_next_write_result_detail",
        lambda tool_name, arguments: calls.append((tool_name, arguments)),
    )

    arguments = {"file_path": "x.py", "old_string": "old", "new_string": "new"}
    result = await _frontend().request_tool_approval(_invocation("update_file", arguments))

    assert result.approved is True
    assert calls == [("update_file", arguments)]


@pytest.mark.asyncio
async def test_cancel_choice_returns_to_human(recording_console, monkeypatch):
    calls = []

    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr(
        v2_approval,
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
        v2_approval,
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
async def test_cycle_approval_mode_updates_policy():
    frontend = _frontend()
    assert frontend.approval_mode_label() == "manual"

    assert frontend.cycle_approval_mode() == "auto edits"
    assert frontend.policy.approval_mode == ApprovalMode.AUTO_EDITS
    assert frontend.policy.auto_approve is False

    assert frontend.cycle_approval_mode() == "auto"
    assert frontend.policy.approval_mode == ApprovalMode.AUTO
    assert frontend.policy.auto_approve is True

    assert frontend.cycle_approval_mode() == "manual"
    assert frontend.policy.approval_mode == ApprovalMode.MANUAL
    assert frontend.policy.auto_approve is False


def test_normal_input_mode_switch_allows_filesystem_writes_before_all_auto():
    frontend = _frontend()
    invocation = _invocation("write_file", {"file_path": "x.py", "content": "print(1)"})
    invocation = ToolInvocation(
        tool_name=invocation.tool_name,
        arguments=invocation.arguments,
        run_id=invocation.run_id,
        node_id=invocation.node_id,
        risk=RiskLevel.WRITES_FS,
    )

    assert frontend.cycle_approval_mode() == "auto edits"
    assert frontend.policy.should_auto_approve(invocation) is True
    assert frontend.policy.approval_mode == ApprovalMode.AUTO_EDITS


def test_normal_input_mode_switch_keeps_code_execution_manual_in_auto_edits():
    frontend = _frontend()
    invocation = ToolInvocation(
        tool_name="bash",
        arguments={"command": "echo hi"},
        run_id="run-1",
        node_id="tools",
        risk=RiskLevel.RUNS_CODE,
    )

    assert frontend.cycle_approval_mode() == "auto edits"
    assert frontend.policy.should_auto_approve(invocation) is False
    assert frontend.policy.approval_mode == ApprovalMode.AUTO_EDITS

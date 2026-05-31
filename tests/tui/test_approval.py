"""approval flow — auto mode, panel rendering, choice → ToolApprovalResult."""

from __future__ import annotations

import pytest

from austere.core.tools.invocation import ToolInvocation
from austere.tui import approval as v2_approval
from austere.tui import state as v2_state


@pytest.fixture(autouse=True)
def reset_approval_state():
    v2_state.UI_STATUS_V2["approval_auto"] = False
    yield
    v2_state.UI_STATUS_V2["approval_auto"] = False


def _invocation(tool_name: str = "run_bash", arguments=None) -> ToolInvocation:
    return ToolInvocation(
        tool_name=tool_name,
        arguments=arguments or {"command": "echo hi"},
        run_id="run-1",
        node_id="tools",
    )


@pytest.mark.asyncio
async def test_auto_mode_skips_prompt(recording_console, monkeypatch):
    v2_state.UI_STATUS_V2["approval_auto"] = True

    async def boom(*a, **kw):
        raise AssertionError("select_prompt_v2 should not be called in auto mode")

    monkeypatch.setattr(v2_approval, "select_prompt_v2", boom)
    result = await v2_approval.on_tool_approval_v2(_invocation())
    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True


@pytest.mark.asyncio
async def test_approve_choice_returns_approved(recording_console, monkeypatch):
    async def fake_select(title, choices, default_index=0):
        return "approve"

    monkeypatch.setattr(v2_approval, "select_prompt_v2", fake_select)
    result = await v2_approval.on_tool_approval_v2(_invocation())
    assert result.approved is True
    assert result.continue_batch is True
    assert result.continue_graph is True


@pytest.mark.asyncio
async def test_deny_choice_blocks_batch(recording_console, monkeypatch):
    async def fake_select(*a, **kw):
        return "deny"

    monkeypatch.setattr(v2_approval, "select_prompt_v2", fake_select)
    result = await v2_approval.on_tool_approval_v2(_invocation())
    assert result.approved is False
    assert result.continue_batch is False
    assert result.continue_graph is False


@pytest.mark.asyncio
async def test_feedback_choice_collects_message(recording_console, monkeypatch):
    async def fake_select(*a, **kw):
        return "feedback"

    async def fake_read(label="you"):
        return "  please retry without rm  "

    monkeypatch.setattr(v2_approval, "select_prompt_v2", fake_select)
    monkeypatch.setattr(v2_approval, "read_prompt_v2", fake_read)

    result = await v2_approval.on_tool_approval_v2(_invocation())
    assert result.approved is False
    assert result.feedback == "please retry without rm"
    assert result.continue_graph is True


@pytest.mark.asyncio
async def test_update_file_approval_includes_diff(recording_console, monkeypatch):
    async def fake_select(*a, **kw):
        return "approve"

    monkeypatch.setattr(v2_approval, "select_prompt_v2", fake_select)

    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={"path": "x.py", "old_text": "foo", "new_text": "bar"},
        run_id="run-1",
        node_id="tools",
    )
    await v2_approval.on_tool_approval_v2(invocation)
    out = recording_console.export_text()
    assert "update_file" in out
    assert "approval required" in out
    assert "x.py" in out
    assert "foo" in out
    assert "bar" in out


@pytest.mark.asyncio
async def test_write_file_approval_title_includes_path(recording_console, monkeypatch):
    async def fake_select(*a, **kw):
        return "approve"

    monkeypatch.setattr(v2_approval, "select_prompt_v2", fake_select)

    invocation = ToolInvocation(
        tool_name="write_file",
        arguments={"path": "dfs.c", "content": "int main(void) { return 0; }"},
        run_id="run-1",
        node_id="tools",
    )
    await v2_approval.on_tool_approval_v2(invocation)
    out = recording_console.export_text()
    assert "approval required" in out
    assert "write_file" in out
    assert "dfs.c" in out
    assert "int main" in out

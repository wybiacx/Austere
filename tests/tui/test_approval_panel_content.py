from __future__ import annotations

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.policy import PolicySet
from austere.tui import adapter as v2_adapter
from austere.tui.adapter import TerminalAdapter
from tests.helpers.tui_approval import _frontend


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

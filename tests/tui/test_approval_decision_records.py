from __future__ import annotations

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.tui import adapter as v2_adapter
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin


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
async def test_canceled_approval_silences_following_denied_event(recording_console, monkeypatch):
    from austere.core.runtime.event import Event, EventKind
    from austere.tui.stream import on_event_v2

    async def fake_select(self, *a, **kw):
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", fake_select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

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
    from austere.tui.stream import on_event_v2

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

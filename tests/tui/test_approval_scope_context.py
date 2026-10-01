from __future__ import annotations

import pytest
from prompt_toolkit.formatted_text import to_plain_text

from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.tui import adapter as v2_adapter
from austere.tui.stream import flush_event_stream_v2, on_event_v2
from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_approval import _frontend, _TtyStdin
from tests.helpers.tui_events import _event


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["read_file", "git_status", "write_file", "update_file"])
@pytest.mark.parametrize("reason", [RiskReason.OUTSIDE_WORKSPACE, RiskReason.GIT_METADATA])
async def test_scope_reason_is_only_in_transient_panel(recording_console, monkeypatch, name, reason):
    headers = []

    async def select(self, title, choices, **kw):
        headers.append(to_plain_text(kw["header"]))
        assert kw["default_index"] == 0
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    path_key = "repo_path" if name == "git_status" else "file_path"
    args = {path_key: "alias", "content": "new content", "old_string": "old value", "new_string": "new value"}
    if name in ("read_file", "git_status"):
        args = {path_key: "alias"}
    resolution = RiskResolution(RiskLevel.DANGEROUS, reason, "/effective/target")
    for kind, data in (
        (EventKind.TOOL_CALL_STARTED, {}),
        (EventKind.POLICY_DECIDED, {"decision": "require_approval", "auto_approved": False}),
        (EventKind.APPROVAL_REQUIRED, {}),
    ):
        on_event_v2(_event(kind, node_id="tools", name=name, arguments=args, **data))
    invocation = ToolInvocation(name, args, "r", "tools", risk=RiskLevel.DANGEROUS, risk_resolution=resolution)
    await _frontend().request_tool_approval(invocation)
    on_event_v2(_event(EventKind.TOOL_CALL_COMPLETED, node_id="tools", name=name, arguments=args, status="ok"))
    header = headers[0]
    assert "/effective/target" in header
    expected = "outside the workspace" if reason == RiskReason.OUTSIDE_WORKSPACE else "Git metadata"
    assert expected in header
    flush_event_stream_v2()
    out = recording_console.export_text()
    if name in ("read_file", "git_status"):
        assert "alias" in header
        assert "alias" not in out
        assert ("Read 1 file" if name == "read_file" else "Ran GitStatus 1 command") in out
    else:
        assert "alias" in out
    assert expected not in out
    assert "/effective/target" not in out
    assert "approval ·" not in out
    if name == "write_file":
        assert "new content" in out
    if name == "update_file":
        assert "old value" in out and "new value" in out
    assert invocation.arguments == args


@pytest.mark.asyncio
async def test_dangerous_without_reason_does_not_claim_outside_workspace(recording_console, monkeypatch):
    headers = []

    async def select(self, title, choices, **kw):
        headers.append(to_plain_text(kw["header"]))
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    await _frontend().request_tool_approval(
        ToolInvocation("read_file", {"file_path": "unknown"}, "r", "tools", risk=RiskLevel.DANGEROUS)
    )
    assert "outside the workspace" not in headers[0]
    assert "Git metadata" not in headers[0]


@pytest.mark.parametrize("name", ["git_status", "git_log", "git_diff", "git_show", "git_refs"])
def test_git_approval_and_call_identify_repo_not_path_filter(recording_console, name):
    ctx = ToolRenderContext(name, arguments={"repo_path": "/other/repo", "path": "src/file.py", "ref": "main"})
    renderer = get_renderer(name)
    assert renderer.approval_title_suffix(ctx) == "/other/repo"
    recording_console.print(renderer.render_approval_detail(ctx))
    detail = recording_console.export_text()
    assert "/other/repo" not in detail
    assert "src/file.py" in detail
    recording_console.print(renderer.render_call(ctx))
    assert "/other/repo" in recording_console.export_text()


@pytest.mark.parametrize("reason", [RiskReason.OUTSIDE_WORKSPACE, RiskReason.GIT_METADATA])
def test_scope_warning_colors_marker_not_details(recording_console, reason):
    from austere.tui.approval import _risk_resolution_detail
    from austere.tui.theme import GLYPHS, PALETTE
    from tests.helpers.tui_styles import rendered_spans

    resolution = RiskResolution(RiskLevel.DANGEROUS, reason, "/effective/target")
    detail = _risk_resolution_detail(resolution, {"file_path": "alias"})
    spans = rendered_spans(recording_console, detail)
    warning = [text.strip() for text, style in spans if style.color.name == PALETTE["warning"]]
    assert warning == [GLYPHS["warning"]]
    assert "requires approval" in detail.plain
    assert "/effective/target" in detail.plain
    assert all(style.color.name in {"default", PALETTE["muted"]} for text, style in spans if "approval" in text)


def test_display_payload_cannot_inject_transient_resolution():
    ctx = ToolRenderContext.from_payload({"name": "read_file", "risk_resolution": {"reason": "outside_workspace"}})
    assert ctx.risk_resolution is None

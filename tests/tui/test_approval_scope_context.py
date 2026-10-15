from __future__ import annotations

import json

import pytest
from prompt_toolkit.formatted_text import to_formatted_text, to_plain_text

from austere.core.runtime.event import EventKind
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.tui import adapter as v2_adapter
from austere.tui.stream import flush_event_stream_v2, on_event_v2
from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_approval import _frontend, _TtyStdin, outside_approval_cases
from tests.helpers.tui_events import _event


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["read_file", "git_status", "write_file", "update_file"])
@pytest.mark.parametrize("reason", [RiskReason.OUTSIDE_WORKSPACE, RiskReason.GIT_METADATA])
async def test_scope_reason_is_only_in_transient_panel(recording_console, monkeypatch, name, reason):
    from austere.tui.theme import GLYPHS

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
    expected = "outside workspace" if reason == RiskReason.OUTSIDE_WORKSPACE else "Git metadata"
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
    assert GLYPHS["section_rule"] * recording_console.width not in out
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
    assert "outside workspace" not in headers[0]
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


def test_git_metadata_warning_colors_marker_not_details(recording_console):
    from austere.tui.approval import _risk_resolution_detail
    from austere.tui.theme import GLYPHS, PALETTE
    from tests.helpers.tui_styles import rendered_spans

    resolution = RiskResolution(RiskLevel.DANGEROUS, RiskReason.GIT_METADATA, "/effective/target")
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


@pytest.mark.asyncio
@pytest.mark.parametrize("case", outside_approval_cases())
async def test_outside_panel_uses_compact_header_and_preserves_details(recording_console, monkeypatch, case):
    from io import StringIO

    from austere.tui.console import create_console, set_console
    from austere.tui.layout import display_tool_name
    from austere.tui.theme import GLYPHS, PALETTE

    invocation = outside_approval_cases()[case]
    original_args = invocation.arguments.copy()
    recording_console = create_console(
        file=StringIO(),
        width=140,
        height=240,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
        record=True,
    )
    set_console(recording_console)
    captured = {}

    async def select(self, title, choices, **kw):
        captured.update(kw)
        assert [value for value, _label in choices] == ["approve", "cancel_to_human"]
        assert kw["default_index"] == 0
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    await _frontend().request_tool_approval(invocation)
    header = captured["header"]
    lines = to_plain_text(header).splitlines()
    rule = GLYPHS["section_rule"] * recording_console.width
    assert lines.count(rule) == 1
    assert lines.pop(0) == rule
    rule_styles = [style for style, text in to_formatted_text(header) if GLYPHS["section_rule"] in text]
    assert rule_styles and all(PALETTE["subtle"] in style for style in rule_styles)
    target = original_args.get("file_path") or original_args.get("repo_path") or original_args["path"]
    assert lines[0].strip() == f"{display_tool_name(invocation.tool_name)} · {target} · outside workspace"
    assert to_plain_text(header).count("outside workspace") == 1
    assert GLYPHS["warning"] not in to_plain_text(header)
    styled_chars = [(style, char) for style, text in to_formatted_text(header) for char in text]
    start = to_plain_text(header).index("outside workspace")
    styles = [style for style, _char in styled_chars[start : start + len("outside workspace")]]
    assert len(styles) == len("outside workspace")
    assert all(PALETTE["muted"] in style and "bold" not in style for style in styles)
    assert "requires approval" not in to_plain_text(header)
    if case == "read-resolved":
        assert lines[1].strip() == f"Resolved target: {invocation.risk_resolution.target}"
    else:
        assert "Resolved target" not in to_plain_text(header)
    if invocation.tool_name in {"write_file", "update_file"}:
        assert lines[1].strip() == ""
        assert not lines[2].lstrip().startswith("│")
        assert lines[3].lstrip().startswith("│")
        assert all(line.strip() != "│" for line in lines)
        assert "9090" in to_plain_text(header)
        if case != "write-create":
            assert "8080" in to_plain_text(header)
        if case == "update-long":
            assert "80 occurrences" in to_plain_text(header)
            assert "port_79" in to_plain_text(header)
        assert captured["presentation"] == "auto"
    else:
        assert "│" not in to_plain_text(header)
        assert captured["presentation"] == "docked"
        for key, value in original_args.items():
            if key in {"file_path", "repo_path", "path", "offset", "limit"}:
                continue
            assert f"{key}:" in to_plain_text(header)
            # Argument values read as JSON (D52): `true`, not Python's `True`.
            assert (value if isinstance(value, str) else json.dumps(value)) in to_plain_text(header)
        if invocation.tool_name == "read_file":
            assert "offset" not in to_plain_text(header)
            assert "limit" not in to_plain_text(header)
            assert "Text range" not in to_plain_text(header)
            assert len(lines) == (2 if case == "read-resolved" else 1)
        if case in {"info", "git-status"}:
            assert len(lines) == 1
        if case in {"git-diff", "git-show"}:
            assert "src/app.py" in to_plain_text(header)
    assert invocation.arguments == original_args
    out = recording_console.export_text()
    assert "outside workspace" not in out
    assert rule not in out


@pytest.mark.asyncio
async def test_outside_fallback_keeps_full_preview_without_duplicate_warning(recording_console, monkeypatch):
    from austere.tui.theme import GLYPHS

    captured = {}

    async def select(self, title, choices, **kw):
        captured.update(kw)
        return "approve"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    await _frontend().request_tool_approval(outside_approval_cases()["update-long"])
    assert captured["header"] is None
    out = recording_console.export_text()
    rule = GLYPHS["section_rule"] * recording_console.width
    assert out.lstrip("\n").splitlines()[0] == rule
    assert out.splitlines().count(rule) == 1
    assert out.count("outside workspace") == 1
    assert "80 occurrences" in out and "port_79" in out
    assert "8080" in out and "9090" in out
    assert "requires approval" not in out

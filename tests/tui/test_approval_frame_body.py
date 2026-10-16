"""The docked approval frame's body (D53): the head rides the top border, the
body has no head line and no rail, and an over-wide title reopens the body
with the full head so the target is never only seen truncated."""

from __future__ import annotations

import pytest
from prompt_toolkit.formatted_text import to_plain_text

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.provider import RiskLevel, RiskReason, RiskResolution
from austere.tui import adapter as v2_adapter
from austere.tui.theme import GLYPHS
from tests.helpers.tui_approval import _frontend, _TtyStdin, outside_approval_cases


async def _framed(recording_console, monkeypatch, invocation: ToolInvocation) -> dict:
    captured: dict = {}

    async def select(self, title, choices, **kw):
        captured.update(kw)
        return "cancel_to_human"

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_select_prompt", select)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    frontend = _frontend()
    monkeypatch.setattr(recording_console, "transcript", frontend.presentation.store)
    await frontend.request_tool_approval(invocation)
    return captured


def _lines(header, width: int) -> list[str]:
    return [line.strip() for line in to_plain_text(header.at_width(width)).splitlines()]


def _write(path: str = "src/demo.py") -> ToolInvocation:
    return ToolInvocation(
        tool_name="write_file",
        arguments={"file_path": path, "content": "print('hi')"},
        run_id="run-1",
        node_id="tools",
    )


@pytest.mark.asyncio
async def test_framed_write_body_opens_with_its_label_and_has_no_rail(recording_console, monkeypatch):
    captured = await _framed(recording_console, monkeypatch, _write())
    assert captured["frame_title"] == [("class:frame.title", "Write"), ("class:frame.title.detail", " · src/demo.py")]
    lines = _lines(captured["header"], 76)
    # One blank row under the titled top border (D54), then the label.
    assert lines[0] == ""
    assert lines[1] == "new file"
    # The label sits right on the code: no blank between them.
    assert lines[2].startswith("1 ") and "print('hi')" in lines[2]
    assert not any(line.startswith(GLYPHS["left_rule"]) for line in lines)
    assert not any("Write ·" in line for line in lines)


@pytest.mark.asyncio
async def test_framed_outside_update_moves_the_scope_onto_the_title(recording_console, monkeypatch):
    captured = await _framed(recording_console, monkeypatch, outside_approval_cases()["update"])
    title = captured["frame_title"]
    assert title[0] == ("class:frame.title", "Update")
    assert title[1][1].endswith(" · outside workspace")
    lines = _lines(captured["header"], 76)
    assert lines[0] == ""
    assert lines[1] == "1 occurrence"
    assert not any(line.startswith(GLYPHS["left_rule"]) for line in lines)
    assert "outside workspace" not in "\n".join(lines)


@pytest.mark.asyncio
async def test_an_over_wide_title_reopens_the_body_with_the_full_head(recording_console, monkeypatch):
    path = "/outside/" + "very_long_directory_name/" * 4 + "config.toml"
    invocation = _write(path)
    captured = await _framed(recording_console, monkeypatch, invocation)
    narrow = _lines(captured["header"], 40)
    # Blank row under the border, the full head, a blank, then the body.
    assert narrow[0] == ""
    head = narrow[1 : narrow.index("", 1)]
    full = " ".join(head)
    assert full.startswith("Write ·") and "config.toml" in full.replace(" ", "")
    assert "new file" in narrow
    wide = _lines(captured["header"], 400)
    assert wide[:2] == ["", "new file"]


@pytest.mark.asyncio
async def test_an_empty_framed_body_stays_empty(recording_console, monkeypatch):
    # An outside read with only hidden arguments has no body: no lone blank row.
    captured = await _framed(recording_console, monkeypatch, outside_approval_cases()["read"])
    assert _lines(captured["header"], 76) == []


def _outside_read(requested: str, target: str) -> ToolInvocation:
    return ToolInvocation(
        tool_name="read_file",
        arguments={"file_path": requested},
        run_id="run-1",
        node_id="tools",
        risk=RiskLevel.DANGEROUS,
        risk_resolution=RiskResolution(RiskLevel.DANGEROUS, RiskReason.OUTSIDE_WORKSPACE, target),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("windows_paths", [False, True], ids=["posix", "windows"])
@pytest.mark.parametrize(
    ("requested", "target", "posix_shown", "windows_shown"),
    [
        ("/tmp/austere/sample.txt", "/private/tmp/austere/sample.txt", False, True),
        ("/var/log/app.log", "/private/var/log/app.log", False, True),
        ("/tmp/link/sample.txt", "/elsewhere/sample.txt", True, True),
        ("/outside/link/target", "/outside/target", True, True),
    ],
    ids=["tmp-alias", "var-alias", "tmp-symlink-elsewhere", "plain-symlink"],
)
async def test_resolved_target_skips_system_aliases_only(
    recording_console, monkeypatch, requested, target, posix_shown, windows_shown, windows_paths
):
    # Model path syntax locally; the POSIX aliases are not Windows aliases.
    separators = ("\\", "/") if windows_paths else ("/",)
    monkeypatch.setattr("austere.tui.layout.paths._display_path_separators", lambda: separators)
    captured = await _framed(recording_console, monkeypatch, _outside_read(requested, target))
    text = to_plain_text(captured["header"].at_width(120))
    shown = windows_shown if windows_paths else posix_shown
    assert ("Resolved target" in text) is shown
    if shown:
        assert target in text


@pytest.mark.asyncio
async def test_resolved_target_skips_a_relative_request_that_lands_on_it(recording_console, monkeypatch, tmp_path):
    from austere.tui.layout import set_display_workspace_root

    set_display_workspace_root(tmp_path)
    invocation = ToolInvocation(
        tool_name="update_file",
        arguments={"file_path": ".git/config", "old_string": "a", "new_string": "b"},
        run_id="run-1",
        node_id="tools",
        risk=RiskLevel.DANGEROUS,
        risk_resolution=RiskResolution(RiskLevel.DANGEROUS, RiskReason.GIT_METADATA, str(tmp_path / ".git/config")),
    )
    captured = await _framed(recording_console, monkeypatch, invocation)
    text = to_plain_text(captured["header"].at_width(120))
    assert "Git metadata" in text
    assert "Resolved target" not in text

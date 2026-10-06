from __future__ import annotations

import pytest

from austere.core.tools.contracts.preview import ToolPreview
from austere.tui.layout import display_tool_name
from austere.tui.layout.naming import _TOOL_DISPLAY_NAMES
from austere.tui.tools import (
    ToolRenderContext,
    ToolRenderer,
    get_renderer,
    register,
    strip_exit_code,
)
from austere.tui.tools.registry import _REGISTRY
from tests.helpers.tui_tool_renderers import _render_to_text


def test_approval_error_details_are_neutral_with_a_danger_marker(recording_console):
    from austere.tui.theme import GLYPHS, PALETTE
    from tests.helpers.tui_styles import rendered_spans

    cases = [ToolRenderContext(name=name) for name in ("bash", "write_file", "update_file", "exit_plan_mode")]
    for name in ("write_file", "update_file", "exit_plan_mode"):
        cases.append(
            ToolRenderContext(
                name=name,
                arguments={"content": "new", "old_string": "old"},
                preview=ToolPreview(tool=name, kind="error", error="preview detail", path="file.txt"),
            )
        )
    for ctx in cases:
        spans = rendered_spans(recording_console, get_renderer(ctx.name).render_approval_detail(ctx))
        colored = [
            text.strip() for text, style in spans if style.color is not None and style.color.name == PALETTE["danger"]
        ]
        assert colored == [GLYPHS["warning"]], ctx.name
        detail = [(text, style) for text, style in spans if text.strip() != GLYPHS["warning"]]
        assert detail and all(style.color.name == "default" for _text, style in detail)
        if ctx.preview:
            assert "preview detail" in "".join(text for text, _style in detail)


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("write_file", {"content": "new content"}, ("new file", "new content")),
        ("update_file", {"old_string": "old", "new_string": "new"}, ("diff (no file context)", "old", "new")),
        ("exit_plan_mode", {}, ("preview unavailable",)),
    ],
)
def test_approval_detail_ignores_other_tools_preview(recording_console, name, arguments, expected):
    ctx = ToolRenderContext(
        name=name,
        arguments=arguments,
        preview=ToolPreview(tool="other_tool", path="other.txt", kind="diff", diff="UNRELATED", content="UNRELATED"),
    )
    out = _render_to_text(recording_console, get_renderer(name).render_approval_detail(ctx))
    for text in expected:
        assert text in out
    assert "UNRELATED" not in out


def test_tool_call_names_and_descriptions_render_without_status_colors(recording_console):
    from austere.tui.theme import PALETTE
    from tests.helpers.tui_styles import rendered_spans

    calls = {
        "bash": {"command": "echo preview", "explanation": "execution description"},
        "explore": {"task_summary": "investigation description", "task": "read-only task"},
        "skill": {"name": "code-review"},
        "external_tool": {"argument": "value"},
    }
    for name, arguments in calls.items():
        rendered = get_renderer(name).render_call(ToolRenderContext(name=name, arguments=arguments))
        spans = rendered_spans(recording_console, rendered)
        assert any(style.color is not None and style.color.name == PALETTE["tool_text"] for _text, style in spans)
        assert all(
            style.color is None
            or style.color.name in {"default", PALETTE["tool_text"], PALETTE["muted"], PALETTE["subtle"]}
            for _text, style in spans
        ), name


def test_registry_returns_generic_for_unknown():
    renderer = get_renderer("definitely_not_registered")
    assert isinstance(renderer, ToolRenderer)
    assert renderer.name == "generic"


def test_registry_finds_registered():
    assert get_renderer("read_file").name == "read_file"
    assert get_renderer("find_files").name == "find_files"
    assert get_renderer("update_file").name == "update_file"
    assert get_renderer("run_bash").name == "run_bash"
    assert get_renderer("bash").name == "bash"
    assert get_renderer("shell").name == "shell"
    assert get_renderer("text_count").name == "text_count"
    assert get_renderer("regex_match").name == "regex_match"
    assert get_renderer("json_parse").name == "json_parse"
    assert get_renderer("date_math").name == "date_math"
    assert get_renderer("hash_text").name == "hash_text"
    assert get_renderer("web_search").name == "web_search"
    assert get_renderer("web_fetch").name == "web_fetch"


def test_register_custom_renderer_overrides():
    class CustomEcho(ToolRenderer):
        name = "echo_custom"

    register(CustomEcho())
    assert get_renderer("echo_custom").name == "echo_custom"


def test_render_context_from_payload_defaults():
    ctx = ToolRenderContext.from_payload({})
    assert ctx.name == "tool"
    assert ctx.arguments == {}
    assert ctx.status == ""
    assert ctx.result_text == ""


def test_render_context_from_payload_full():
    ctx = ToolRenderContext.from_payload(
        {"name": "read_file", "arguments": {"path": "x"}, "status": "ok", "text": "hi"}
    )
    assert ctx.name == "read_file"
    assert ctx.arguments == {"path": "x"}
    assert ctx.status == "ok"
    assert ctx.result_text == "hi"


def test_strip_exit_code_parses_trailing_marker():
    code, body = strip_exit_code("line one\nline two\n[exit code: 0]")
    assert code == 0
    assert "line one" in body
    assert "[exit code" not in body


def test_strip_exit_code_returns_none_when_missing():
    code, body = strip_exit_code("just text")
    assert code is None
    assert body == "just text"


def test_generic_result_still_truncates_from_the_tail(recording_console):
    body = "\n".join(f"row {i}" for i in range(20))
    ctx = ToolRenderContext(name="mystery_tool", status="ok", result_text=body)
    out = _render_to_text(recording_console, get_renderer("mystery_tool").render_result(ctx))
    assert "row 0" in out
    assert "row 19" not in out
    assert "more lines" in out


def test_safe_renderer_error_paths_use_error_blocks(recording_console):
    cases = [
        ("text_count", "Error: text exceeds 100000 characters"),
        ("date_math", "Error: operation must be one of add_days, diff_days, weekday"),
        ("hash_text", "Error: algorithm must be one of sha256, sha1, md5, blake2b"),
        ("json_parse", "Error: Expecting value"),
        ("regex_match", "Error: regex timed out (2s limit)"),
        ("web_search", "Error: web search failed: TAVILY_API_KEY not found in environment"),
        ("web_fetch", "Error: web fetch failed: boom"),
    ]
    for name, result_text in cases:
        rendered = get_renderer(name).render_result(ToolRenderContext(name=name, status="ok", result_text=result_text))
        out = _render_to_text(recording_console, rendered)
        if name == "web_fetch":
            assert out.splitlines()[0].strip() == "WebFetch"
            assert out.splitlines()[1].strip().startswith("⎿ failed · ")
        else:
            assert f"{display_tool_name(name)} · error" in out
        assert "Error:" in out
        # web tools hang the error under a ⎿ branch (like bash); the other safe
        # tools keep the │ rail.
        if name in ("web_search", "web_fetch"):
            assert "⎿" in out
            assert "│" not in out
        else:
            assert "│" in out


def test_generic_renderer_handles_unknown_tool(recording_console):
    ctx = ToolRenderContext(name="mystery_tool", arguments={"foo": "bar"}, status="ok", result_text="done")
    renderer = get_renderer("mystery_tool")
    out_call = _render_to_text(recording_console, renderer.render_call(ctx))
    out_result = _render_to_text(recording_console, renderer.render_result(ctx))
    # An unknown/MCP tool keeps its raw registered name — never PascalCased —
    # so it can never be conflated with a first-party tool in audit records.
    assert "mystery_tool" in out_call
    assert "MysteryTool" not in out_call
    assert "foo" in out_call
    assert "mystery_tool" in out_result
    assert "done" in out_result


def test_display_tool_name_maps_first_party_and_preserves_unknown():
    # Known first-party tools get their curated label.
    assert display_tool_name("write_file") == "Write"
    assert display_tool_name("bash") == "Bash"
    assert display_tool_name("git_status") == "GitStatus"
    assert display_tool_name("explore") == "Explore"
    assert display_tool_name("subagent_kill") == "SubagentKill"
    # Unknown / external (MCP) tools keep their raw registered name verbatim —
    # never a lossy PascalCase rule that could collide with a first-party tool.
    assert display_tool_name("write") == "write"
    assert display_tool_name("getURL") == "getURL"
    assert display_tool_name("geturl") == "geturl"
    assert display_tool_name("some_mcp_tool") == "some_mcp_tool"


def test_display_tool_name_never_conflates_distinct_tools():
    # The two collision families the generic PascalCase rule would have merged.
    assert display_tool_name("write") != display_tool_name("write_file")
    assert display_tool_name("getURL") != display_tool_name("geturl")


def test_display_tool_name_marks_external_tool_named_like_a_first_party_label():
    # An MCP tool whose raw name lands exactly on a first-party label is marked
    # so approval/audit never read it as the first-party tool that owns "Write".
    assert display_tool_name("Write") == "Write (external)"
    assert display_tool_name("Bash") == "Bash (external)"
    assert display_tool_name("Write") != display_tool_name("write_file")
    assert display_tool_name("Bash") != display_tool_name("bash")


def test_every_registered_renderer_has_a_display_name():
    # A new first-party renderer without a mapping would silently render its raw
    # snake_case name; this keeps the allow-list complete as tools are added.
    # Only real builtin renderers count — other tests register ad-hoc renderers
    # into the shared registry from the test module.
    for name, renderer in _REGISTRY.items():
        if not type(renderer).__module__.startswith("austere.tui.tools."):
            continue
        assert name in _TOOL_DISPLAY_NAMES, f"{name} missing from _TOOL_DISPLAY_NAMES"

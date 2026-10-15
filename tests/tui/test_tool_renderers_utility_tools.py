from __future__ import annotations

import json

from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


def test_calculator_result_shows_value(recording_console):
    ctx = ToolRenderContext(name="calculator", status="ok", result_text="42")
    rendered = get_renderer("calculator").render_result(ctx)
    out = _render_to_text(recording_console, rendered)
    assert "42" in out
    assert "│" not in out


def test_hash_text_hides_input_and_shows_digest(recording_console):
    secret = "secret payload"
    call_ctx = ToolRenderContext(name="hash_text", arguments={"text": secret, "algorithm": "sha256"})
    out_call = _render_to_text(recording_console, get_renderer("hash_text").render_call(call_ctx))
    assert "sha256" in out_call
    assert "14 bytes" in out_call
    assert secret not in out_call

    result = json.dumps({"algorithm": "sha256", "bytes": 14, "hex": "abc123"})
    result_ctx = ToolRenderContext(name="hash_text", status="ok", result_text=result)
    out_result = _render_to_text(recording_console, get_renderer("hash_text").render_result(result_ctx))
    assert "HashText · sha256 · 14 bytes" in out_result
    assert "abc123" in out_result


def test_json_parse_result_omits_pretty_wrapper(recording_console):
    result = json.dumps(
        {
            "valid": True,
            "type": "dict",
            "path": "items.0.name",
            "value": "alpha",
            "pretty": '{\n  "items": [\n    {"name": "alpha"}\n  ]\n}',
        }
    )
    call_ctx = ToolRenderContext(name="json_parse", arguments={"text": '{"secret": true}', "path": "items.0.name"})
    out_call = _render_to_text(recording_console, get_renderer("json_parse").render_call(call_ctx))
    assert "JsonParse" in out_call
    assert "path items.0.name" in out_call
    assert "secret" not in out_call

    result_ctx = ToolRenderContext(name="json_parse", status="ok", result_text=result)
    out_result = _render_to_text(recording_console, get_renderer("json_parse").render_result(result_ctx))
    assert "JsonParse · dict · items.0.name" in out_result
    assert "value · alpha" in out_result
    assert "pretty" not in out_result


def test_json_parse_structured_value_reads_as_json(recording_console):
    result = json.dumps({"valid": True, "type": "list", "path": "", "value": ["a", None, True]})
    result_ctx = ToolRenderContext(name="json_parse", status="ok", result_text=result)
    out = _render_to_text(recording_console, get_renderer("json_parse").render_result(result_ctx))
    assert 'value · ["a", null, true]' in out
    assert "list len" not in out


def test_generic_argument_preview_spells_values_as_json(recording_console):
    # Generic and MCP tools show their raw arguments: JSON literals, short
    # structures inline, long ones folded to a count — never Python reprs or
    # a structure cut off mid-way.
    arguments = {
        "flag": True,
        "limit": None,
        "ratio": 0.5,
        "tags": ["a", "b", "c"],
        "ids": list(range(60)),
        "filter": {"field": "x" * 130, "op": "eq"},
        "sort": [{"by": "date"}],
    }
    ctx = ToolRenderContext(name="mcp__tracker__search", arguments=arguments)
    out = _render_to_text(recording_console, get_renderer(ctx.name).render_approval_detail(ctx))
    assert "true" in out and "null" in out and "0.5" in out
    assert '["a", "b", "c"]' in out
    assert "<60 items>" in out
    assert "<2 keys>" in out
    assert "<1 item>" in out  # nested: folded even though it is short
    for python_spelling in ("True", "None", "list len", "dict keys"):
        assert python_spelling not in out


def test_regex_match_hides_input_text_and_summarizes_matches(recording_console):
    call_ctx = ToolRenderContext(
        name="regex_match",
        arguments={"pattern": "foo\\d+", "text": "secret foo1", "ignore_case": True},
    )
    out_call = _render_to_text(recording_console, get_renderer("regex_match").render_call(call_ctx))
    assert "/foo\\d+/" in out_call
    assert "11 chars" in out_call
    assert "ignore case" in out_call
    assert "secret" not in out_call

    result = json.dumps(
        {
            "matched": True,
            "match_count_returned": 1,
            "truncated": False,
            "matches": [{"span": [7, 11], "match": "foo1", "groups": [], "groupdict": {}}],
        }
    )
    result_ctx = ToolRenderContext(name="regex_match", status="ok", result_text=result)
    out_result = _render_to_text(recording_console, get_renderer("regex_match").render_result(result_ctx))
    assert "RegexMatch · 1 match" in out_result
    assert "7..11 foo1" in out_result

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


def test_calculator_call_is_single_line(recording_console):
    ctx = ToolRenderContext(name="calculator", arguments={"expression": "2 + 2"})
    out = _render_to_text(recording_console, get_renderer("calculator").render_call(ctx))
    assert "Calculator · 2 + 2" in out
    assert "│" not in out


def test_get_current_time_call_with_format_is_single_line(recording_console):
    ctx = ToolRenderContext(name="get_current_time", arguments={"format": "%Y-%m-%d"})
    out = _render_to_text(recording_console, get_renderer("get_current_time").render_call(ctx))
    assert "GetCurrentTime · format %Y-%m-%d" in out
    assert "│" not in out


def test_text_count_result_is_summary_line(recording_console):
    result = json.dumps({"characters": 12, "words": 3, "lines": 2, "substring_occurrences": 1})
    ctx = ToolRenderContext(name="text_count", status="ok", result_text=result)
    out = _render_to_text(recording_console, get_renderer("text_count").render_result(ctx))
    assert "TextCount · 12 chars · 3 words · 2 lines · substring 1" in out
    assert "{" not in out


def test_date_math_result_is_summary_line(recording_console):
    result = json.dumps(
        {
            "operation": "add_days",
            "input": "2026-06-11",
            "days": 7,
            "result": "2026-06-18",
            "weekday": "Thursday",
        }
    )
    ctx = ToolRenderContext(name="date_math", status="ok", result_text=result)
    out = _render_to_text(recording_console, get_renderer("date_math").render_result(ctx))
    assert "2026-06-11 + 7d = 2026-06-18" in out
    assert "Thursday" in out
    assert "{" not in out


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


def test_hash_text_digest_is_plain_body_not_accent():
    # D9/C9 守卫：摘要 hex 是数据，数据即正文走 body，不用 accent 高亮。
    result = json.dumps({"algorithm": "sha256", "bytes": 14, "hex": "abc123"})
    result_ctx = ToolRenderContext(name="hash_text", status="ok", result_text=result)
    rendered = get_renderer("hash_text").render_result(result_ctx)
    assert rendered.renderables[1].style == "body"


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

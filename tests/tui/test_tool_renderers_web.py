from __future__ import annotations

import pytest

from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


@pytest.mark.parametrize("cache_hit", [False, True])
def test_successful_web_answer_is_two_lines_without_answer_or_diagnostics(recording_console, cache_hit):
    metadata = {
        "query": "Which conditions apply?",
        "final_url": "https://example.com/docs",
        "cache_hit": cache_hit,
        "fetched_at": "2026-09-20T00:00:00+00:00",
        "coverage": "Read: L1-L10; unread: none",
        "source_uri": "austere://web/source.md",
        "answer_uri": "austere://tool-output/answer.txt",
        "model": "reader-model",
        "calls": 1,
        "usage": {"total_tokens": 25},
        "duration_ms": 12000,
        "answer": "This saved answer must not be displayed. " * 100,
    }
    ctx = ToolRenderContext(name="web_fetch", status="ok", display_metadata={"web_fetch": metadata})
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    assert len(out.strip().splitlines()) == 2
    assert "example.com" in out and "12s" in out
    assert "completed · reader-model · 25 tokens" in out
    assert ("cached page" in out) == cache_hit
    for hidden in ("Which conditions", "L1-L10", "austere://", "saved answer", "2026-09-20"):
        assert hidden not in out


@pytest.mark.parametrize("status, label", [("ok", "partially read"), ("error", "failed"), ("timeout", "timed out")])
def test_web_answer_shows_actual_limitations(recording_console, status, label):
    limitation = "Only the first segment was read."
    ctx = ToolRenderContext(
        name="web_fetch",
        status=status,
        display_metadata={
            "web_fetch": {
                "final_url": "https://example.com/docs",
                "partial": True,
                "limitation": limitation,
                "model": "reader",
                "usage": {"total_tokens": 25},
            }
        },
    )
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    assert label in out
    assert limitation in out
    assert "austere://" not in out


def test_web_search_result_is_compact_summary(recording_console):
    text = (
        "[Answer]\nAustere is a project.\n\n"
        "[Results]\n"
        "1. Austere docs\n"
        "   URL: https://example.com/docs\n"
        "   Content snippet\n"
        "2. Repo\n"
        "   URL: https://github.com/example/austere\n"
        "   Content snippet"
    )
    ctx = ToolRenderContext(name="web_search", status="ok", result_text=text)
    out = _render_to_text(recording_console, get_renderer("web_search").render_result(ctx))
    assert "WebSearch · 2 results" in out
    assert "answer · Austere is a project." in out
    assert "Austere docs · example.com" in out
    assert "Repo · github.com" in out


def test_web_search_merges_query_into_head_and_uses_branch(recording_console):
    # The call block is suppressed, so the merged result head carries the query;
    # the body hangs under a ⎿ branch (no │), like the bash execution block.
    text = "[Answer]\nX.\n\n[Results]\n1. First\n   URL: https://example.com/1"
    ctx = ToolRenderContext(
        name="web_search", status="ok", result_text=text, arguments={"query": "latest news", "max_results": 10}
    )
    renderer = get_renderer("web_search")
    assert renderer.suppress_call is True
    assert renderer.result_bullet_style(ctx) == "success"
    assert renderer.result_bullet_style(ToolRenderContext(name="web_search", status="error")) == "danger"
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert 'WebSearch · "latest news" · 1 result' in out
    assert "⎿" in out
    assert "│" not in out


def test_web_approval_uses_bash_form_with_full_args(recording_console):
    # Borrow bash's approval form: no │ rail (approval_detail_ruled False), a
    # concise title, but the body keeps the FULL query and every param — even a
    # long query that preview_value would truncate to "<N chars>".
    r = get_renderer("web_search")
    assert r.approval_detail_ruled is False
    long_query = "最新发布的大语言模型 2026年7月 完整对比与评测 " * 4  # > 120 chars
    ctx = ToolRenderContext(
        name="web_search", arguments={"query": long_query, "max_results": 10, "search_depth": "advanced"}
    )
    # Title stays a concise (truncated) preview.
    assert r.approval_title_suffix(ctx).startswith('"')
    out = _render_to_text(recording_console, r.render_approval_detail(ctx))
    assert "chars>" not in out  # NOT truncated
    assert "最新发布的大语言模型" in out
    assert "max_results" in out
    assert "search_depth" in out

    rf = get_renderer("web_fetch")
    assert rf.approval_detail_ruled is False
    cf = ToolRenderContext(name="web_fetch", arguments={"url": "https://www.example.com/docs/x?q=" + "a" * 200})
    assert rf.approval_title_suffix(cf) == "www.example.com"
    out = _render_to_text(recording_console, rf.render_approval_detail(cf))
    assert "chars>" not in out
    assert "aaaaaaaa" in out  # full URL query string present


def test_web_fetch_result_is_compact_summary(recording_console):
    text = (
        "[Fetch]\n"
        "URL: https://example.com/docs\n"
        "Final URL: https://www.example.com/docs\n"
        "Status: 200\n"
        "Content-Type: text/html; charset=utf-8\n"
        "Content-Length: 5000\n"
        "Extractor: html_markdown\n"
        "Extracted-Characters: 120\n"
        "Content-Truncated: true\n"
        "Notice: Only a small amount of Markdown was extracted.\n\n"
        "[Content]\n"
        "Austere documentation with enough content to render a compact preview."
    )
    ctx = ToolRenderContext(name="web_fetch", status="ok", result_text=text)
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    # The domain lives in the merged head now (no duplicate "source" body line);
    # the body hangs under a ⎿ branch, no │ rail.
    assert "WebFetch · www.example.com · 200 · extracted 120 chars · content truncated" in out
    assert "source" not in out
    assert "⎿" in out
    assert "│" not in out
    assert "type · text/html; charset=utf-8" in out
    assert "notice · Only a small amount of Markdown was extracted." in out
    assert "Austere documentation" in out

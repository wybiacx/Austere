from __future__ import annotations

import pytest

from austere.tui.tools import (
    ToolRenderContext,
    get_renderer,
)
from tests.helpers.tui_tool_renderers import _render_to_text


@pytest.mark.parametrize("cache_hit", [False, True])
def test_successful_web_answer_has_separate_status_without_answer_or_diagnostics(recording_console, cache_hit):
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
    lines = out.strip().splitlines()
    assert len(lines) == 2
    assert "example.com" in lines[0] and "12s" in lines[0]
    assert "completed" not in lines[0]
    assert lines[1].strip() == "⎿ completed"
    assert ("cached page" in lines[0]) == cache_hit
    for hidden in (
        "reader-model",
        "tokens",
        "Which conditions",
        "L1-L10",
        "austere://",
        "saved answer",
        "2026-09-20",
    ):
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
    assert out.splitlines()[0].strip() == "WebFetch · example.com"
    assert out.splitlines()[1].strip() == f"⎿ {label} · {limitation}"
    assert "austere://" not in out


@pytest.mark.parametrize("status, label", [("error", "failed"), ("timeout", "timed out")])
def test_web_fetch_acquisition_failure_uses_metadata(recording_console, status, label):
    ctx = ToolRenderContext(
        name="web_fetch",
        status=status,
        result_text="Error: web_fetch failed: verbose fallback",
        display_metadata={
            "web_fetch_error": {
                "url": "https://example.com/path",
                "duration_ms": 2000,
                "reason": "connection unavailable",
            }
        },
    )
    renderer = get_renderer("web_fetch")
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert out.splitlines()[0].strip() == "WebFetch · example.com · 2s"
    assert out.splitlines()[1].strip() == f"⎿ {label} · connection unavailable"
    assert "verbose fallback" not in out
    assert renderer.result_bullet_style(ctx) == "danger"


def test_web_fetch_old_error_keeps_source_and_failure_signal(recording_console):
    ctx = ToolRenderContext(
        name="web_fetch", status="ok", arguments={"url": "https://example.com/"}, result_text="Error: old failure"
    )
    renderer = get_renderer("web_fetch")
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert out.splitlines()[0].strip() == "WebFetch · example.com"
    assert out.splitlines()[1].strip() == "⎿ failed · Error: old failure"
    assert renderer.result_bullet_style(ctx) == "danger"


@pytest.mark.parametrize("with_metadata", [True, False])
@pytest.mark.parametrize("url", ["https://[broken", "https://[not-an-ip]"])
def test_web_fetch_invalid_url_error_falls_back_to_raw_source(recording_console, with_metadata, url):
    metadata = {"web_fetch_error": {"url": url, "reason": "Invalid IPv6 URL"}} if with_metadata else {}
    ctx = ToolRenderContext(
        name="web_fetch",
        status="error",
        arguments={"url": url},
        result_text="Error: web_fetch failed: Invalid IPv6 URL",
        display_metadata=metadata,
    )
    renderer = get_renderer("web_fetch")
    out = _render_to_text(recording_console, renderer.render_result(ctx))
    assert out.splitlines()[0].strip() == f"WebFetch · {url}"
    assert out.splitlines()[1].strip().startswith("⎿ failed · ")
    assert "Invalid IPv6 URL" in out
    assert renderer.result_bullet_style(ctx) == "danger"


def test_web_fetch_limits_each_diagnostic_without_losing_save_failure(recording_console):
    recording_console.width = 40
    ctx = ToolRenderContext(
        name="web_fetch",
        status="error",
        result_text="answer must stay hidden",
        display_metadata={
            "web_fetch": {
                "final_url": "https://example.com/",
                "model": "reader",
                "usage": {"total_tokens": 999},
                "limitation": " ".join(f"reason{i}" for i in range(400)),
                "persist_error": "output store unavailable",
            }
        },
    )
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    assert "failed" in out and "reason0" in out
    assert "reason399" not in out and "…" in out
    assert "output store unavailable" in out
    assert len(out.strip().splitlines()) <= 5
    assert "answer must stay hidden" not in out and "reader" not in out and "999" not in out


def test_web_fetch_failure_without_reason_only_shows_status(recording_console):
    ctx = ToolRenderContext(name="web_fetch", status="error", arguments={"url": "https://example.com/"})
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    assert [line.strip() for line in out.splitlines()] == ["WebFetch · example.com", "⎿ failed"]


@pytest.mark.parametrize("width", [40, 200])
@pytest.mark.parametrize(
    "status, partial, label",
    [
        ("ok", False, "completed"),
        ("ok", True, "partially read"),
        ("error", False, "failed"),
        ("timeout", False, "timed out"),
    ],
)
def test_web_fetch_status_always_starts_on_a_new_line(recording_console, width, status, partial, label):
    recording_console.width = width
    ctx = ToolRenderContext(
        name="web_fetch",
        status=status,
        display_metadata={"web_fetch": {"final_url": "https://example.com/", "partial": partial, "duration_ms": 12000}},
    )
    out = _render_to_text(recording_console, get_renderer("web_fetch").render_result(ctx))
    assert [line.strip() for line in out.splitlines()] == ["WebFetch · example.com · 12s", f"⎿ {label}"]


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


def test_web_search_deepseek_style_result_without_answer(recording_console):
    text = (
        "[Results]\n"
        "1. First result\n"
        "   URL: https://example.com/1\n"
        "   Summary text\n"
        "   Date: 2026-06-01T00:00:00+00:00\n"
        "   Authority: 3"
    )
    ctx = ToolRenderContext(
        name="web_search",
        status="ok",
        result_text=text,
        arguments={"query": "latest news", "max_results": 5},
    )
    out = _render_to_text(recording_console, get_renderer("web_search").render_result(ctx))

    assert 'WebSearch · "latest news" · 1 result' in out
    assert "First result · example.com" in out
    assert "answer ·" not in out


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

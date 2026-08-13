"""web 域：web_search / web_fetch 的合并块与结果摘要解析。"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from rich.console import Group, RenderableType
from rich.text import Text

from austere.tui.blocks import _result_block
from austere.tui.layout import branch_ruled, info_line, key_value_lines
from austere.tui.theme import GLYPHS
from austere.tui.tools.base import (
    ToolRenderContext,
    ToolRenderer,
    _compact_text,
    _is_error_result,
    _safe_error_block,
    _tool_head,
)
from austere.tui.tools.registry import register


def _full_args_approval_detail(ctx: ToolRenderContext) -> RenderableType:
    """Approval body listing every argument with its FULL (untruncated) value —
    web tools use this so the complete query / URL and all params stay visible
    before approval, even while the title keeps a concise preview."""
    args = ctx.arguments_for_display
    if not args:
        return Text("(no arguments)", style="muted")
    pairs = [(key, str(value)) for key, value in args.items()]
    return key_value_lines(pairs, key_style="approval.key", val_style="approval.value")


class WebSearchRenderer(ToolRenderer):
    name = "web_search"
    # The call block is suppressed: the merged result carries the query in its
    # head, so the transcript reads as one bash-like block (● head + ⎿ output).
    suppress_call = True
    # Borrow bash's approval form: no │ rail, a tool-blue top rule, and the full
    # argument body below a concise title.
    approval_detail_ruled = False

    def result_bullet_style(self, ctx):
        return "success" if (ctx.status == "ok" or ctx.status == "") else "danger"

    def approval_title_suffix(self, ctx):
        query = str(ctx.arguments.get("query", "") or "")
        return f'"{_compact_text(query, 80)}"' if query else ""

    def render_approval_detail(self, ctx):
        # Concise title, but the body keeps the FULL query and every param.
        return _full_args_approval_detail(ctx)

    def render_call(self, ctx):
        query = str(ctx.arguments.get("query", "") or "")
        max_results = ctx.arguments.get("max_results")
        extra = f'"{_compact_text(query, 80)}"'
        if max_results is not None:
            extra = f"{extra} {GLYPHS['label_sep']} {max_results} results"
        return _tool_head("web_search", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("web_search", ctx, branch=True)
        summary = _parse_web_search_result(ctx.result_text)
        if summary is None:
            return _result_block("web_search", "ok", ctx.result_text, kind="ok", branch=True)
        answer, results = summary
        result_count = len(results)
        sep = f" {GLYPHS['label_sep']} "
        query = str(ctx.arguments.get("query", "") or "")
        extra_parts = [f'"{_compact_text(query, 80)}"'] if query else []
        extra_parts.append(f"{result_count} result{'s' if result_count != 1 else ''}")
        head = info_line("web_search", extra=sep.join(extra_parts))
        body = Text()
        if answer:
            body.append("answer", style="label.tool")
            body.append(sep, style="muted")
            body.append(_compact_text(answer, 120), style="muted")
        for index, (title, url) in enumerate(results[:5], start=1):
            if body.plain:
                body.append("\n")
            domain = urlparse(url).netloc or url
            body.append(f"{index}. ", style="subtle")
            body.append(_compact_text(title, 80), style="body")
            if domain:
                body.append(f"{sep}{domain}", style="muted")
        omitted = result_count - 5
        if omitted > 0:
            body.append(f"\n… {omitted} more result(s)", style="muted")
        if body.plain:
            return Group(head, branch_ruled(body, glyph_style="left_rule.tool"))
        return head


class WebFetchRenderer(ToolRenderer):
    name = "web_fetch"
    # Call block suppressed: the merged result head carries the domain, so the
    # transcript reads as one bash-like block (● head + ⎿ output).
    suppress_call = True
    # Borrow bash's approval form: no │ rail, top rule, full argument body.
    approval_detail_ruled = False

    def result_bullet_style(self, ctx):
        return "success" if (ctx.status == "ok" or ctx.status == "") else "danger"

    def approval_title_suffix(self, ctx):
        url = str(ctx.arguments.get("url", "") or "")
        domain = urlparse(url).netloc or url
        return _compact_text(domain, 80) if domain else ""

    def render_approval_detail(self, ctx):
        # Concise (domain) title, but the body keeps the FULL URL and every param.
        return _full_args_approval_detail(ctx)

    def render_call(self, ctx):
        url = str(ctx.arguments.get("url", "") or "")
        domain = urlparse(url).netloc or url
        extra = _compact_text(domain, 80)
        max_chars = ctx.arguments.get("max_chars")
        if max_chars is not None:
            extra = f"{extra} {GLYPHS['label_sep']} {max_chars} chars"
        return _tool_head("web_fetch", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("web_fetch", ctx, branch=True)
        summary = _parse_web_fetch_result(ctx.result_text)
        if summary is None:
            return _result_block("web_fetch", "ok", ctx.result_text, kind="ok", branch=True)

        sep = f" {GLYPHS['label_sep']} "
        status = summary.get("Status", "")
        content_type = summary.get("Content-Type", "")
        characters = summary.get("Extracted-Characters", "")
        content_truncated = summary.get("Content-Truncated", "").lower() == "true"
        final_url = summary.get("Final URL", "")
        requested = str(ctx.arguments.get("url", "") or "")
        domain = urlparse(final_url or requested).netloc or (final_url or requested)
        # Domain lives in the head now (no duplicate "source" body line).
        extra_parts = [part for part in (_compact_text(domain, 80) if domain else "", status) if part]
        if characters:
            extra_parts.append(f"extracted {characters} chars")
        if content_truncated:
            extra_parts.append("content truncated")
        head = info_line("web_fetch", extra=sep.join(extra_parts))

        body = Text()
        if content_type:
            body.append("type", style="label.tool")
            body.append(sep, style="muted")
            body.append(_compact_text(content_type, 100), style="muted")
        notice = summary.get("Notice", "")
        if notice:
            if body.plain:
                body.append("\n")
            body.append("notice", style="label.tool")
            body.append(sep, style="muted")
            body.append(_compact_text(notice, 140), style="muted")
        content = summary.get("_content", "")
        if content:
            if body.plain:
                body.append("\n")
            body.append(_compact_text(content, 180), style="body")
        if body.plain:
            return Group(head, branch_ruled(body, glyph_style="left_rule.tool"))
        return head


def _parse_web_search_result(text: str) -> tuple[str, list[tuple[str, str]]] | None:
    if "[Answer]" not in text and "[Results]" not in text:
        return None

    answer = ""
    if "[Answer]" in text:
        answer_part = text.split("[Answer]", 1)[1]
        answer = answer_part.split("[Results]", 1)[0].strip()

    results: list[tuple[str, str]] = []
    if "[Results]" in text:
        results_part = text.split("[Results]", 1)[1].strip()
        chunks = re.split(r"\n(?=\d+\. )", results_part)
        for chunk in chunks:
            lines = [line.strip() for line in chunk.splitlines() if line.strip()]
            if not lines:
                continue
            title = re.sub(r"^\d+\.\s*", "", lines[0]).strip() or "(no title)"
            url = ""
            for line in lines[1:]:
                if line.startswith("URL:"):
                    url = line.removeprefix("URL:").strip()
                    break
            results.append((title, url))
    return answer, results


def _parse_web_fetch_result(text: str) -> dict[str, str] | None:
    if "[Fetch]" not in text or "[Content]" not in text:
        return None
    fetch_part, content = text.split("[Content]", 1)
    summary: dict[str, str] = {}
    for raw_line in fetch_part.splitlines():
        line = raw_line.strip()
        if not line or line == "[Fetch]" or ":" not in line:
            continue
        key, value = line.split(":", 1)
        summary[key.strip()] = value.strip()
    summary["_content"] = content.strip()
    return summary


register(WebSearchRenderer())
register(WebFetchRenderer())

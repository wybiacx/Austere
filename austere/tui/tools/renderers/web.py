"""web 域：web_search / web_fetch 的合并块与结果摘要解析。"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from rich.console import Group, RenderableType
from rich.text import Text

from austere.tui import messages
from austere.tui.blocks import ClampedOutput, ClampedRenderable, block, result_block
from austere.tui.blocks.execution_details import ExecutionDetails
from austere.tui.layout import (
    LABEL_SEP,
    compact,
    count_phrase,
    format_turn_duration,
    info_line,
    key_value_lines,
    omitted_more_note,
)
from austere.tui.tools.base import (
    ToolRenderContext,
    ToolRenderer,
    is_error_result,
    safe_error_block,
    tool_head,
)
from austere.tui.tools.registry import register


def _full_args_approval_detail(ctx: ToolRenderContext) -> RenderableType:
    """Approval body listing every argument with its FULL (untruncated) value —
    web tools use this so the complete query / URL and all params stay visible
    before approval, even while the title keeps a concise preview."""
    args = ctx.arguments_for_display
    if not args:
        return Text(messages.text("tools.approval.no_arguments"), style="muted")
    pairs = [(key, str(value)) for key, value in args.items()]
    return key_value_lines(pairs, key_style="approval.key", val_style="approval.value")


class WebSearchRenderer(ToolRenderer):
    name = "web_search"
    # The call block is suppressed: the merged result carries the query in its
    # head, so the transcript reads as one bash-like block (● head + ⎿ output).
    suppress_call = True
    # Borrow bash's approval form: no │ rail, a neutral top rule, and the full
    # argument body below a concise title.
    approval_detail_ruled = False

    def result_bullet_style(self, ctx):
        return "success" if (ctx.status == "ok" or ctx.status == "") else "danger"

    def approval_title_suffix(self, ctx):
        query = str(ctx.arguments.get("query", "") or "")
        return f'"{compact(query, 80)}"' if query else ""

    def render_approval_detail(self, ctx):
        # Concise title, but the body keeps the FULL query and every param.
        return _full_args_approval_detail(ctx)

    def render_call(self, ctx):
        query = str(ctx.arguments.get("query", "") or "")
        max_results = ctx.arguments.get("max_results")
        extra = f'"{compact(query, 80)}"'
        if max_results is not None:
            extra = f"{extra}{LABEL_SEP}{count_phrase(max_results, 'result')}"
        return tool_head("web_search", extra)

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("web_search", ctx, branch=True)
        summary = _parse_web_search_result(ctx.result_text)
        if summary is None:
            return result_block("web_search", "ok", ctx.result_text, kind="ok", branch=True)
        answer, results = summary
        result_count = len(results)
        sep = LABEL_SEP
        query = str(ctx.arguments.get("query", "") or "")
        extra_parts = [f'"{compact(query, 80)}"'] if query else []
        extra_parts.append(count_phrase(result_count, "result"))
        head = info_line("web_search", extra=sep.join(extra_parts))
        body = Text()
        if answer:
            body.append(messages.text("tools.web.search.answer_label"), style="label.tool")
            body.append(sep, style="muted")
            body.append(compact(answer, 120), style="muted")
        for index, (title, url) in enumerate(results[:5], start=1):
            if body.plain:
                body.append("\n")
            domain = url_domain(url)
            body.append(f"{index}. ", style="subtle")
            body.append(compact(title, 80), style="body")
            if domain:
                body.append(f"{sep}{domain}", style="muted")
        omitted = result_count - 5
        if omitted > 0:
            body.append(f"\n{omitted_more_note(omitted, noun='result')}", style="muted")
        if body.plain:
            return block(head, body)
        return head


def url_domain(url: str) -> str:
    """The host to show for `url`, or `url` itself when it has none or does
    not parse. A model-supplied URL can be malformed (`https://[broken`
    raises in `urlparse`), and naming the call must never be what fails."""
    try:
        return urlparse(url).netloc or url
    except ValueError:
        return url


class WebFetchRenderer(ToolRenderer):
    name = "web_fetch"
    # Call block suppressed: the merged result head carries the domain, so the
    # transcript reads as one bash-like block (● head + ⎿ output).
    suppress_call = True
    # Borrow bash's approval form: no │ rail, top rule, full argument body.
    approval_detail_ruled = False

    def result_bullet_style(self, ctx):
        return "danger" if is_error_result(ctx) else "success"

    def approval_title_suffix(self, ctx):
        url = str(ctx.arguments.get("url", "") or "")
        domain = url_domain(url)
        return compact(domain, 80) if domain else ""

    def render_approval_detail(self, ctx):
        # Concise (domain) title, but the body keeps the FULL URL and every param.
        return _full_args_approval_detail(ctx)

    def render_call(self, ctx):
        url = str(ctx.arguments.get("url", "") or "")
        domain = url_domain(url)
        extra = compact(domain, 80)
        max_chars = ctx.arguments.get("max_chars")
        if max_chars is not None:
            extra = f"{extra}{LABEL_SEP}{count_phrase(max_chars, 'char')}"
        return tool_head("web_fetch", extra)

    def render_result(self, ctx):
        metadata = ctx.display_metadata.get("web_fetch")
        if isinstance(metadata, dict):
            return self._render_answer(ctx, metadata)
        failure = ctx.display_metadata.get("web_fetch_error")
        if isinstance(failure, dict):
            return self._render_answer(ctx, failure)
        if is_error_result(ctx):
            return self._render_answer(ctx, {"reason": ctx.result_text})
        summary = _parse_web_fetch_result(ctx.result_text)
        if summary is None:
            return result_block("web_fetch", "ok", ctx.result_text, kind="ok", branch=True)

        sep = LABEL_SEP
        status = summary.get("Status", "")
        content_type = summary.get("Content-Type", "")
        characters = summary.get("Extracted-Characters", "")
        content_truncated = summary.get("Content-Truncated", "").lower() == "true"
        final_url = summary.get("Final URL", "")
        requested = str(ctx.arguments.get("url", "") or "")
        domain = url_domain(final_url or requested)
        # Domain lives in the head now (no duplicate "source" body line).
        extra_parts = [part for part in (compact(domain, 80) if domain else "", status) if part]
        if characters:
            extra_parts.append(messages.text("tools.web.fetch.extracted", chars=count_phrase(characters, "char")))
        if content_truncated:
            extra_parts.append(messages.text("tools.web.fetch.content_truncated"))
        head = info_line("web_fetch", extra=sep.join(extra_parts))

        body = Text()
        if content_type:
            body.append(messages.text("tools.web.fetch.type_label"), style="label.tool")
            body.append(sep, style="muted")
            body.append(compact(content_type, 100), style="muted")
        notice = summary.get("Notice", "")
        if notice:
            if body.plain:
                body.append("\n")
            body.append(messages.text("tools.web.fetch.notice_label"), style="label.tool")
            body.append(sep, style="muted")
            body.append(compact(notice, 140), style="muted")
        content = summary.get("_content", "")
        if content:
            if body.plain:
                body.append("\n")
            body.append(compact(content, 180), style="body")
        if body.plain:
            return block(head, body)
        return head

    def render_details(self, ctx, *, note=None, duration_ms=None):
        metadata = ctx.display_metadata.get("web_fetch") or ctx.display_metadata.get("web_fetch_error")
        metadata = metadata if isinstance(metadata, dict) else {}
        if not metadata:
            # Legacy saved output contains only Markdown, not the [Fetch] header.
            summary = _parse_web_fetch_result(ctx.result_text)
            if summary is not None:
                metadata = {"limitation": summary.get("Notice", "")}
        context = [str(ctx.arguments.get(key) or "") for key in ("url", "query")]
        context.extend(str(metadata[key]) for key in ("reason", "limitation", "persist_error") if metadata.get(key))
        head = self._render_answer(ctx, metadata)
        return ExecutionDetails(
            head,
            "\n".join(value for value in context if value),
            ctx.result_text,
            ctx.output_reference(),
            body_format="markdown",
            truncated=bool(ctx.output.get("context_truncated") or ctx.output.get("source_truncated")),
        )

    def _render_answer(self, ctx, metadata):
        source = str(metadata.get("final_url") or metadata.get("url") or ctx.arguments.get("url") or "")
        # Validation errors retain the invalid URL as their display source.
        domain = url_domain(source)
        head = info_line("web_fetch", extra=compact(domain, 70))
        failed = is_error_result(ctx)
        status_key = "tools.web.fetch.completed"
        if ctx.status == "timeout":
            status_key = "tools.web.fetch.timed_out"
        elif failed:
            status_key = "tools.web.fetch.failed"
        elif metadata.get("partial"):
            status_key = "tools.web.fetch.partial"
        if metadata.get("cache_hit"):
            head.append(LABEL_SEP + messages.text("tools.web.fetch.cache_hit"), style="muted")
        duration_ms = metadata.get("duration_ms")
        if isinstance(duration_ms, (int, float)) and duration_ms >= 0:
            head.append(LABEL_SEP + format_turn_duration(duration_ms / 1000), style="muted")
        summary = Text(messages.text(status_key), style="danger" if failed else "muted")
        details = [str(metadata[field]) for field in ("reason", "limitation", "persist_error") if metadata.get(field)]
        if details:
            summary.append(LABEL_SEP, style="muted")
            summary.append(details[0], style="body")
        body = Group(
            ClampedRenderable(summary, max_lines=2),
            *(ClampedOutput(detail, max_lines=2) for detail in details[1:]),
        )
        return block(head, body, rule_style="left_rule.danger" if failed else "left_rule.tool")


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
            title = re.sub(r"^\d+\.\s*", "", lines[0]).strip() or messages.text("tools.web.search.no_title")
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

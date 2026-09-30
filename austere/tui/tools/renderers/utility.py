"""utility 域：轻量工具（calculator/time/text/date/hash/json/regex）、skill 与 task 工具。"""

from __future__ import annotations

import json
from typing import Any

from rich.console import Group, RenderableType
from rich.text import Text

from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES
from austere.tui import messages
from austere.tui.blocks import result_block
from austere.tui.layout import LABEL_SEP, compact, count_phrase, info_line, omitted_more_note
from austere.tui.tools.base import (
    ToolRenderContext,
    ToolRenderer,
    is_error_result,
    safe_error_block,
    tool_head,
)
from austere.tui.tools.registry import register


class CalculatorRenderer(ToolRenderer):
    name = "calculator"

    def render_call(self, ctx):
        expr = str(ctx.arguments.get("expression", ""))
        return tool_head(ctx.name or self.name, compact(expr))

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block(ctx.name or self.name, ctx)
        empty = messages.text("tools.utility.empty_result")
        return info_line(ctx.name or self.name, extra=compact(ctx.result_text.strip() or empty))


class CalculateAliasRenderer(CalculatorRenderer):
    name = "calculate"


class GetCurrentTimeRenderer(ToolRenderer):
    name = "get_current_time"
    quiet_result_on_ok = False

    def render_call(self, ctx):
        fmt = ctx.arguments.get("format")
        if fmt:
            return tool_head("get_current_time", messages.text("tools.utility.time.format", format=compact(str(fmt))))
        return tool_head("get_current_time")

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("get_current_time", ctx)
        return info_line("get_current_time", extra=ctx.result_text.strip())


class TextCountRenderer(ToolRenderer):
    name = "text_count"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        extra = count_phrase(len(text), "char")
        substring = ctx.arguments.get("substring")
        if isinstance(substring, str) and substring:
            substring_note = messages.text("tools.utility.text_count.substring", value=compact(substring, 32))
            extra = f"{extra}{LABEL_SEP}{substring_note}"
        return tool_head("text_count", extra)

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("text_count", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return result_block("text_count", "ok", ctx.result_text, kind="ok", lang="json")
        parts = [
            count_phrase(data.get("characters", 0), "char"),
            count_phrase(data.get("words", 0), "word"),
            count_phrase(data.get("lines", 0), "line"),
        ]
        if "substring_occurrences" in data:
            occurrences = data.get("substring_occurrences", 0)
            parts.append(messages.text("tools.utility.text_count.substring", value=occurrences))
        return info_line("text_count", extra=LABEL_SEP.join(parts))


class DateMathRenderer(ToolRenderer):
    name = "date_math"

    def render_call(self, ctx):
        operation = str(ctx.arguments.get("operation", "") or "")
        date_value = str(ctx.arguments.get("date_value", "") or "")
        return tool_head("date_math", f"{operation}{LABEL_SEP}{date_value}".strip())

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("date_math", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return result_block("date_math", "ok", ctx.result_text, kind="ok", lang="json")
        operation = str(data.get("operation", "") or "")
        if operation == "add_days":
            extra = (
                f"{data.get('input', '')} + {data.get('days', 0)}d = {data.get('result', '')}"
                f"{LABEL_SEP}{data.get('weekday', '')}"
            )
        elif operation == "diff_days":
            days = count_phrase(data.get("days", 0), "day")
            extra = messages.text(
                "tools.utility.date.diff_days",
                start=data.get("date_value", ""),
                end=data.get("other_date", ""),
                days=days,
            )
        elif operation == "weekday":
            extra = f"{data.get('date', '')}{LABEL_SEP}{data.get('weekday', '')}"
        else:
            extra = compact(ctx.result_text)
        return info_line("date_math", extra=extra.strip())


class HashTextRenderer(ToolRenderer):
    name = "hash_text"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        algorithm = str(ctx.arguments.get("algorithm", "sha256") or "sha256")
        byte_count = count_phrase(len(text.encode("utf-8")), "byte")
        return tool_head("hash_text", f"{algorithm}{LABEL_SEP}{byte_count}")

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("hash_text", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return result_block("hash_text", "ok", ctx.result_text, kind="ok")
        algorithm = str(data.get("algorithm", "") or "")
        byte_count = count_phrase(data.get("bytes", 0), "byte")
        digest = str(data.get("hex", "") or "")
        head = info_line("hash_text", extra=f"{algorithm}{LABEL_SEP}{byte_count}")
        body = Text(f"  {digest}", style="body") if digest else Text("")
        return Group(head, body) if digest else head


class JsonParseRenderer(ToolRenderer):
    name = "json_parse"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        path = str(ctx.arguments.get("path", "") or "")
        extra = count_phrase(len(text), "char")
        if path:
            extra = f"{extra}{LABEL_SEP}{messages.text('tools.utility.json.path', path=path)}"
        return tool_head("json_parse", extra)

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("json_parse", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return result_block("json_parse", "ok", ctx.result_text, kind="ok", lang="json")
        json_type = str(data.get("type", "") or "json")
        path = str(data.get("path", "") or "")
        value = data.get("value")
        extra = json_type
        if path:
            extra = f"{extra}{LABEL_SEP}{path}"
        head = info_line("json_parse", extra=extra)
        value_text = _json_value_summary(value)
        value_label = messages.text("tools.utility.json.value_label")
        return Group(head, Text(f"  {value_label}{LABEL_SEP}{value_text}", style="muted"))


class RegexMatchRenderer(ToolRenderer):
    name = "regex_match"

    def render_call(self, ctx):
        pattern = str(ctx.arguments.get("pattern", "") or "")
        text = str(ctx.arguments.get("text", "") or "")
        extra = f"/{compact(pattern, 48)}/{LABEL_SEP}{count_phrase(len(text), 'char')}"
        if ctx.arguments.get("ignore_case"):
            extra = f"{extra}{LABEL_SEP}{messages.text('tools.utility.regex.ignore_case')}"
        return tool_head("regex_match", extra)

    def render_result(self, ctx):
        if is_error_result(ctx):
            return safe_error_block("regex_match", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return result_block("regex_match", "ok", ctx.result_text, kind="ok", lang="json")
        count = int(data.get("match_count_returned", 0) or 0)
        matched = bool(data.get("matched"))
        truncated = bool(data.get("truncated"))
        extra = messages.text("tools.utility.regex.no_matches") if not matched else count_phrase(count, "match")
        if truncated:
            extra = f"{extra}{LABEL_SEP}{messages.text('tools.utility.regex.truncated')}"
        head = info_line("regex_match", extra=extra)
        matches = data.get("matches")
        if not isinstance(matches, list) or not matches:
            return head
        body = Text()
        for index, match in enumerate(matches[:5], start=1):
            if index > 1:
                body.append("\n")
            span = match.get("span") if isinstance(match, dict) else None
            snippet = match.get("match", "") if isinstance(match, dict) else ""
            body.append(f"  {index}. ", style="subtle")
            if isinstance(span, list) and len(span) == 2:
                body.append(f"{span[0]}..{span[1]} ", style="muted")
            body.append(compact(str(snippet), 80), style="body")
        omitted = len(matches) - 5
        if omitted > 0:
            body.append(f"\n  {omitted_more_note(omitted, noun='match')}", style="muted")
        return Group(head, body)


class SkillRenderer(ToolRenderer):
    """Skill details for errors and unbatched calls; successful loads join the
    read-only tally. The manual body belongs to the model, not the transcript."""

    name = "skill"

    def render_call(self, ctx):
        return tool_head("skill", str(ctx.arguments.get("name", "") or "?"))

    def render_result(self, ctx):
        # Success is recorded by the read-only tally (or an unbatched call head),
        # and its manual body belongs to the model's context, not the transcript.
        if is_error_result(ctx):
            return safe_error_block("skill", ctx)
        return None


class _TaskToolRenderer(ToolRenderer):
    """Successful task calls update the latest task list rather than adding
    operation records; failures still have their own transcript error block."""

    suppress_call = True

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        if is_error_result(ctx):
            return safe_error_block(ctx.name, ctx)
        return None


def _parse_json_object(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return None


def _json_value_summary(value: Any) -> str:
    if isinstance(value, dict):
        return f"<dict keys={len(value)}>"
    if isinstance(value, list):
        return f"<list len={len(value)}>"
    if isinstance(value, str):
        return compact(value, 120)
    return compact(json.dumps(value, ensure_ascii=False), 120)


register(CalculatorRenderer())
register(CalculateAliasRenderer())
register(GetCurrentTimeRenderer())
register(TextCountRenderer())
register(RegexMatchRenderer())
register(JsonParseRenderer())
register(DateMathRenderer())
register(HashTextRenderer())
register(SkillRenderer())
for _task_name in TASK_TOOL_NAMES:
    _task_tool = _TaskToolRenderer()
    _task_tool.name = _task_name
    register(_task_tool)

"""utility 域：轻量工具（calculator/time/text/date/hash/json/regex）、skill 与 task 工具。"""

from __future__ import annotations

import json
from typing import Any

from rich.console import Group, RenderableType
from rich.text import Text

from austere.core.tools.implementations.tasks import TASK_TOOL_NAMES
from austere.tui.blocks import _result_block
from austere.tui.layout import info_line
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


class CalculatorRenderer(ToolRenderer):
    name = "calculator"

    def render_call(self, ctx):
        expr = str(ctx.arguments.get("expression", ""))
        return _tool_head(ctx.name or self.name, _compact_text(expr))

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block(ctx.name or self.name, ctx)
        return info_line(ctx.name or self.name, extra=_compact_text(ctx.result_text.strip() or "(empty)"))


class CalculateAliasRenderer(CalculatorRenderer):
    name = "calculate"


class GetCurrentTimeRenderer(ToolRenderer):
    name = "get_current_time"
    quiet_result_on_ok = False

    def render_call(self, ctx):
        fmt = ctx.arguments.get("format")
        if fmt:
            return _tool_head("get_current_time", f"format {_compact_text(str(fmt))}")
        return _tool_head("get_current_time")

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("get_current_time", ctx)
        return info_line("get_current_time", extra=ctx.result_text.strip())


class TextCountRenderer(ToolRenderer):
    name = "text_count"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        extra = f"{len(text)} chars"
        substring = ctx.arguments.get("substring")
        if isinstance(substring, str) and substring:
            extra = f"{extra} {GLYPHS['label_sep']} substring {_compact_text(substring, 32)}"
        return _tool_head("text_count", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("text_count", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("text_count", "ok", ctx.result_text, kind="ok", lang="json")
        parts = [
            f"{data.get('characters', 0)} chars",
            f"{data.get('words', 0)} words",
            f"{data.get('lines', 0)} lines",
        ]
        if "substring_occurrences" in data:
            parts.append(f"substring {data.get('substring_occurrences', 0)}")
        return info_line("text_count", extra=f" {GLYPHS['label_sep']} ".join(parts))


class DateMathRenderer(ToolRenderer):
    name = "date_math"

    def render_call(self, ctx):
        operation = str(ctx.arguments.get("operation", "") or "")
        date_value = str(ctx.arguments.get("date_value", "") or "")
        return _tool_head("date_math", f"{operation} {GLYPHS['label_sep']} {date_value}".strip())

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("date_math", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("date_math", "ok", ctx.result_text, kind="ok", lang="json")
        operation = str(data.get("operation", "") or "")
        if operation == "add_days":
            extra = (
                f"{data.get('input', '')} + {data.get('days', 0)}d = {data.get('result', '')} "
                f"{GLYPHS['label_sep']} {data.get('weekday', '')}"
            )
        elif operation == "diff_days":
            extra = f"{data.get('date_value', '')} to {data.get('other_date', '')} = {data.get('days', 0)} days"
        elif operation == "weekday":
            extra = f"{data.get('date', '')} {GLYPHS['label_sep']} {data.get('weekday', '')}"
        else:
            extra = _compact_text(ctx.result_text)
        return info_line("date_math", extra=extra.strip())


class HashTextRenderer(ToolRenderer):
    name = "hash_text"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        algorithm = str(ctx.arguments.get("algorithm", "sha256") or "sha256")
        return _tool_head("hash_text", f"{algorithm} {GLYPHS['label_sep']} {len(text.encode('utf-8'))} bytes")

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("hash_text", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("hash_text", "ok", ctx.result_text, kind="ok")
        algorithm = str(data.get("algorithm", "") or "")
        byte_count = data.get("bytes", 0)
        digest = str(data.get("hex", "") or "")
        head = info_line("hash_text", extra=f"{algorithm} {GLYPHS['label_sep']} {byte_count} bytes")
        body = Text(f"  {digest}", style="accent") if digest else Text("")
        return Group(head, body) if digest else head


class JsonParseRenderer(ToolRenderer):
    name = "json_parse"

    def render_call(self, ctx):
        text = str(ctx.arguments.get("text", "") or "")
        path = str(ctx.arguments.get("path", "") or "")
        extra = f"{len(text)} chars"
        if path:
            extra = f"{extra} {GLYPHS['label_sep']} path {path}"
        return _tool_head("json_parse", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("json_parse", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("json_parse", "ok", ctx.result_text, kind="ok", lang="json")
        json_type = str(data.get("type", "") or "json")
        path = str(data.get("path", "") or "")
        value = data.get("value")
        extra = json_type
        if path:
            extra = f"{extra} {GLYPHS['label_sep']} {path}"
        head = info_line("json_parse", extra=extra)
        value_text = _json_value_summary(value)
        return Group(head, Text(f"  value {GLYPHS['label_sep']} {value_text}", style="muted"))


class RegexMatchRenderer(ToolRenderer):
    name = "regex_match"

    def render_call(self, ctx):
        pattern = str(ctx.arguments.get("pattern", "") or "")
        text = str(ctx.arguments.get("text", "") or "")
        extra = f"/{_compact_text(pattern, 48)}/ {GLYPHS['label_sep']} {len(text)} chars"
        if ctx.arguments.get("ignore_case"):
            extra = f"{extra} {GLYPHS['label_sep']} ignore case"
        return _tool_head("regex_match", extra)

    def render_result(self, ctx):
        if _is_error_result(ctx):
            return _safe_error_block("regex_match", ctx)
        data = _parse_json_object(ctx.result_text)
        if not isinstance(data, dict):
            return _result_block("regex_match", "ok", ctx.result_text, kind="ok", lang="json")
        count = int(data.get("match_count_returned", 0) or 0)
        matched = bool(data.get("matched"))
        truncated = bool(data.get("truncated"))
        extra = "no matches" if not matched else f"{count} match{'es' if count != 1 else ''}"
        if truncated:
            extra = f"{extra} {GLYPHS['label_sep']} truncated"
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
            body.append(_compact_text(str(snippet), 80), style="body")
        omitted = len(matches) - 5
        if omitted > 0:
            body.append(f"\n  ... {omitted} more match(es)", style="muted")
        return Group(head, body)


class SkillRenderer(ToolRenderer):
    """Loading a skill is a notable event, but its manual body belongs to the
    model's context, not the transcript — one line in, one line out."""

    name = "skill"

    def render_call(self, ctx):
        return _tool_head("skill", str(ctx.arguments.get("name", "") or "?"))

    def render_result(self, ctx):
        # Loading a skill succeeds silently — the call block already named it,
        # and its manual body belongs to the model's context, not the transcript.
        if _is_error_result(ctx):
            return _safe_error_block("skill", ctx)
        return None


class _TaskToolRenderer(ToolRenderer):
    """Task tools surface in the pinned live task panel, so successful calls
    render nothing at all; only failures reach the transcript."""

    suppress_call = True

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        if _is_error_result(ctx):
            return _safe_error_block(ctx.name, ctx)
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
        return _compact_text(value, 120)
    return _compact_text(json.dumps(value, ensure_ascii=False), 120)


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

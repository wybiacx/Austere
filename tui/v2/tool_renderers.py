"""Tool renderer registry — the core extension point for v2 TUI.

加新工具或自定义现有工具渲染：写一个 `ToolRenderer` 子类并 `register()`，
不需要改 events.py。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from rich.console import Group, RenderableType
from rich.markdown import Markdown
from rich.padding import Padding
from rich.syntax import Syntax
from rich.text import Text

from tui.v2.layout import (
    key_value_lines,
    labeled_block,
    left_ruled,
    status_line,
)
from tui.v2.theme import GLYPHS


_RESULT_PREVIEW_LINES = 12
_WRITE_PREVIEW_LINES = 16
_EXIT_CODE_RE = re.compile(r"^\[exit code: (-?\d+)\]\s*$")


@dataclass
class ToolRenderContext:
    """传给每个渲染钩子的统一上下文。"""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    status: str = ""
    result_text: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "ToolRenderContext":
        args = payload.get("arguments", {})
        if not isinstance(args, dict):
            args = {}
        return cls(
            name=str(payload.get("name", "") or "tool"),
            arguments=args,
            status=str(payload.get("status", "") or ""),
            result_text=str(payload.get("text", "") or ""),
        )


# ── base / generic renderer ──────────────────────────────────────────────────


class ToolRenderer:
    """所有 renderer 的基类。子类至少覆盖 `name`。"""

    name: str = "generic"
    quiet_result_on_ok: bool = False

    def render_call(self, ctx: ToolRenderContext) -> RenderableType:
        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append(ctx.name, style="label.tool")

        body = self._format_args(ctx.arguments)
        return Group(head, Text(""), left_ruled(body, rule_style="left_rule.tool"))

    def render_result(self, ctx: ToolRenderContext) -> RenderableType | None:
        ok = ctx.status == "ok" or ctx.status == ""
        if self.quiet_result_on_ok and ok:
            return None

        exit_code, body_text = _strip_exit_code(ctx.result_text)
        if not ok:
            return _result_block(ctx.name, ctx.status, body_text, kind="error")

        extra = f"exit {exit_code}" if exit_code is not None else ""
        return _result_block(
            ctx.name,
            "ok",
            body_text,
            extra=extra,
            kind="ok",
        )

    def render_approval_detail(self, ctx: ToolRenderContext) -> RenderableType:
        if not ctx.arguments:
            return Text("(no arguments)", style="muted")
        pairs = [(key, _preview_value(ctx.arguments[key])) for key in ctx.arguments]
        return key_value_lines(pairs, key_style="approval.key", val_style="approval.value")

    # helpers

    def _format_args(self, arguments: dict[str, Any]) -> RenderableType:
        if not arguments:
            return Text("(no arguments)", style="muted")
        pairs = [(key, _preview_value(arguments[key])) for key in arguments]
        return key_value_lines(pairs)


# ── filesystem ───────────────────────────────────────────────────────────────


class ReadFileRenderer(ToolRenderer):
    name = "read_file"
    quiet_result_on_ok = True

    def _format_args(self, arguments):
        pairs = [("path", str(arguments.get("path", ".")))]
        if "offset" in arguments or "limit" in arguments:
            offset = arguments.get("offset", 0)
            limit = arguments.get("limit", -1)
            pairs.append(("range", f"offset={offset}  limit={limit}"))
        return key_value_lines(pairs)


class ListDirectoryRenderer(ToolRenderer):
    name = "list_directory"
    quiet_result_on_ok = True

    def _format_args(self, arguments):
        pairs = [("path", str(arguments.get("path", ".")))]
        if arguments.get("recursive"):
            pairs.append(("recursive", "true"))
        return key_value_lines(pairs)


class GrepRenderer(ToolRenderer):
    name = "grep"
    quiet_result_on_ok = True

    def _format_args(self, arguments):
        pairs = [
            ("pattern", _preview_value(arguments.get("pattern", ""))),
            ("path", str(arguments.get("path", "."))),
        ]
        return key_value_lines(pairs)


class FileInfoRenderer(ToolRenderer):
    name = "file_info"
    quiet_result_on_ok = True

    def _format_args(self, arguments):
        return key_value_lines([("path", str(arguments.get("path", ".")))])


class WriteFileRenderer(ToolRenderer):
    name = "write_file"

    def render_call(self, ctx):
        path = str(ctx.arguments.get("path", "?"))
        content = ctx.arguments.get("content", "")
        if not isinstance(content, str):
            content = str(content)
        lines = content.splitlines() or [""]
        preview_lines = lines[:_WRITE_PREVIEW_LINES]
        omitted = len(lines) - len(preview_lines)

        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append("write_file", style="label.tool")
        head.append(f"  {len(content)} chars", style="muted")

        meta = key_value_lines([("path", path)])
        code = Syntax(
            "\n".join(preview_lines),
            _guess_lang(path),
            theme="ansi_dark",
            background_color="default",
            line_numbers=False,
            word_wrap=False,
        )
        body = [meta, code]
        if omitted > 0:
            body.append(Text(f"… {omitted} more line(s)", style="muted"))
        return Group(head, Text(""), left_ruled(Group(*body), rule_style="left_rule.tool"))

    def render_result(self, ctx):
        if ctx.status != "ok":
            return _result_block("write_file", ctx.status, ctx.result_text, kind="error")
        path = str(ctx.arguments.get("path", "?"))
        return status_line("ok", "write_file", extra=path)


class UpdateFileRenderer(ToolRenderer):
    name = "update_file"

    def render_call(self, ctx):
        # 调用阶段不展开 diff（diff 留给 approval / result），只展示 path。
        path = str(ctx.arguments.get("path", "?"))
        expected = ctx.arguments.get("expected_replacements", 1)
        pairs = [("path", path), ("expected", str(expected))]
        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append("update_file", style="label.tool")
        return Group(head, Text(""), left_ruled(key_value_lines(pairs), rule_style="left_rule.tool"))

    def render_approval_detail(self, ctx):
        path = str(ctx.arguments.get("path", "?"))
        expected = ctx.arguments.get("expected_replacements", 1)
        old_text = ctx.arguments.get("old_text")
        new_text = ctx.arguments.get("new_text")

        head = key_value_lines(
            [("path", path), ("expected", str(expected))],
            key_style="approval.key",
            val_style="approval.value",
        )

        if not isinstance(old_text, str) or not isinstance(new_text, str):
            missing = [
                key for key in ("old_text", "new_text")
                if not isinstance(ctx.arguments.get(key), str) or ctx.arguments.get(key) == ""
            ]
            return Group(
                head,
                Text(f"missing arguments: {', '.join(missing) or 'old_text/new_text'}", style="danger"),
            )

        import difflib

        diff_context = max(len(old_text.splitlines()), len(new_text.splitlines()))
        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(),
                new_text.splitlines(),
                fromfile="before",
                tofile="after",
                lineterm="",
                n=diff_context,
            )
        )
        diff = _render_diff_lines(diff_lines)
        return Group(head, Padding(diff, (1, 0, 0, 0)))

    def render_result(self, ctx):
        if ctx.status != "ok":
            return _result_block("update_file", ctx.status, ctx.result_text, kind="error")
        path = str(ctx.arguments.get("path", "?"))
        return status_line("ok", "update_file", extra=path)


# ── execution ────────────────────────────────────────────────────────────────


class RunBashRenderer(ToolRenderer):
    name = "run_bash"

    def render_call(self, ctx):
        command = str(ctx.arguments.get("command", ""))
        timeout = ctx.arguments.get("timeout")
        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append("run_bash", style="label.tool")
        if timeout is not None:
            head.append(f"  timeout={timeout}s", style="muted")

        code = Syntax(
            command,
            "bash",
            theme="ansi_dark",
            background_color="default",
            line_numbers=False,
            word_wrap=True,
        )
        return Group(head, Text(""), left_ruled(code, rule_style="left_rule.tool"))

    def render_result(self, ctx):
        exit_code, body_text = _strip_exit_code(ctx.result_text)
        ok = ctx.status == "ok" and (exit_code is None or exit_code == 0)
        kind = "ok" if ok else "error"
        extra = f"exit {exit_code}" if exit_code is not None else ""
        status = "ok" if ok else (ctx.status or "error")
        return _result_block("run_bash", status, body_text, extra=extra, kind=kind, lang="bash")


class RunPythonRenderer(ToolRenderer):
    name = "run_python"

    def render_call(self, ctx):
        code = str(ctx.arguments.get("code", ""))
        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append("run_python", style="label.tool")

        body = Syntax(
            code,
            "python",
            theme="ansi_dark",
            background_color="default",
            line_numbers=False,
            word_wrap=False,
        )
        return Group(head, Text(""), left_ruled(body, rule_style="left_rule.tool"))

    def render_result(self, ctx):
        exit_code, body_text = _strip_exit_code(ctx.result_text)
        ok = ctx.status == "ok"
        return _result_block(
            "run_python",
            "ok" if ok else (ctx.status or "error"),
            body_text,
            extra=f"exit {exit_code}" if exit_code is not None else "",
            kind="ok" if ok else "error",
            lang="python",
        )


# ── light ────────────────────────────────────────────────────────────────────


class CalculatorRenderer(ToolRenderer):
    name = "calculator"

    def render_call(self, ctx):
        expr = str(ctx.arguments.get("expression", ""))
        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append("calculator", style="label.tool")
        body = Text(expr, style="body")
        return Group(head, Text(""), left_ruled(body, rule_style="left_rule.tool"))

    def render_result(self, ctx):
        if ctx.status != "ok":
            return _result_block("calculator", ctx.status, ctx.result_text, kind="error")
        return labeled_block(
            f"tool {GLYPHS['label_sep']} calculator {GLYPHS['label_sep']} ok",
            Text(ctx.result_text.strip() or "(empty)", style="accent"),
            label_style="label.tool",
            rule_style="left_rule.tool",
        )


class CalculateAliasRenderer(CalculatorRenderer):
    name = "calculate"


class GetCurrentTimeRenderer(ToolRenderer):
    name = "get_current_time"
    quiet_result_on_ok = False

    def render_call(self, ctx):
        head = Text()
        head.append("tool", style="label.tool")
        head.append(f" {GLYPHS['label_sep']} ", style="muted")
        head.append("get_current_time", style="label.tool")
        fmt = ctx.arguments.get("format")
        if fmt:
            return Group(head, Text(""), left_ruled(Text(f"format: {fmt}", style="muted"), rule_style="left_rule.tool"))
        return head

    def render_result(self, ctx):
        if ctx.status != "ok":
            return _result_block("get_current_time", ctx.status, ctx.result_text, kind="error")
        return status_line("ok", "get_current_time", extra=ctx.result_text.strip())


# ── registry ────────────────────────────────────────────────────────────────


_REGISTRY: dict[str, ToolRenderer] = {}
_GENERIC = ToolRenderer()


def register(renderer: ToolRenderer) -> ToolRenderer:
    _REGISTRY[renderer.name] = renderer
    return renderer


def get_renderer(name: str) -> ToolRenderer:
    return _REGISTRY.get(name, _GENERIC)


def _register_builtins() -> None:
    for renderer in (
        ReadFileRenderer(),
        ListDirectoryRenderer(),
        GrepRenderer(),
        FileInfoRenderer(),
        WriteFileRenderer(),
        UpdateFileRenderer(),
        RunBashRenderer(),
        RunPythonRenderer(),
        CalculatorRenderer(),
        CalculateAliasRenderer(),
        GetCurrentTimeRenderer(),
    ):
        register(renderer)


_register_builtins()


# ── helpers ─────────────────────────────────────────────────────────────────


def _preview_value(value: Any) -> str:
    if isinstance(value, str):
        if "\n" in value or len(value) > 120:
            return f"<{len(value)} chars>"
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return repr(value)
    if isinstance(value, list):
        return f"<list len={len(value)}>"
    if isinstance(value, dict):
        try:
            return json.dumps(value, ensure_ascii=False)[:120]
        except Exception:
            return f"<dict keys={len(value)}>"
    return str(value)[:120]


def _strip_exit_code(text: str) -> tuple[int | None, str]:
    lines = (text or "").splitlines()
    if not lines:
        return None, text or ""
    match = _EXIT_CODE_RE.match(lines[-1].strip())
    if match:
        return int(match.group(1)), "\n".join(lines[:-1])
    return None, text


def _result_block(
    name: str,
    status: str,
    text: str,
    *,
    extra: str = "",
    kind: str = "ok",
    lang: str | None = None,
) -> RenderableType:
    head = status_line(status, name, extra=extra)
    body_lines = (text or "").splitlines() or [""]
    preview = body_lines[:_RESULT_PREVIEW_LINES]
    omitted = len(body_lines) - len(preview)

    rule_style = {
        "ok": "left_rule.tool",
        "error": "left_rule.danger",
    }.get(kind, "left_rule.tool")

    if not preview or all(not line.strip() for line in preview):
        return head

    body_text = "\n".join(preview)
    if lang and kind == "ok":
        body: RenderableType = Syntax(
            body_text,
            lang,
            theme="ansi_dark",
            background_color="default",
            line_numbers=False,
            word_wrap=False,
        )
    else:
        text_style = "body" if kind == "ok" else "danger"
        body = Text(body_text, style=text_style)

    parts: list[RenderableType] = [body]
    if omitted > 0:
        parts.append(Text(f"… {omitted} more line(s)", style="muted"))

    return Group(head, Text(""), left_ruled(Group(*parts), rule_style=rule_style))


def _render_diff_lines(lines: list[str]) -> RenderableType:
    if not lines:
        return Text("(no textual diff)", style="muted")
    out = Text()
    for i, line in enumerate(lines):
        if line.startswith(("--- ", "+++ ")):
            style = "diff.header"
        elif line.startswith("@@"):
            style = "diff.hunk"
        elif line.startswith("+"):
            style = "diff.add"
        elif line.startswith("-"):
            style = "diff.remove"
        else:
            style = "diff.context"
        out.append(line, style=style)
        if i != len(lines) - 1:
            out.append("\n")
    return out


def _guess_lang(path: str) -> str:
    if path.endswith((".py",)):
        return "python"
    if path.endswith((".js", ".jsx")):
        return "javascript"
    if path.endswith((".ts", ".tsx")):
        return "typescript"
    if path.endswith((".md",)):
        return "markdown"
    if path.endswith((".json",)):
        return "json"
    if path.endswith((".yaml", ".yml")):
        return "yaml"
    if path.endswith((".sh", ".bash")):
        return "bash"
    if path.endswith((".toml",)):
        return "toml"
    return "text"


def _markdown_body(text: str) -> RenderableType:
    """工具结果中可能含 markdown，按需调用。"""
    return Markdown(text)

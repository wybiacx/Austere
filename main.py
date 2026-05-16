#!/usr/bin/env python3
"""Agentic Learn — 统一交互式 REPL，支持在 AustereReAct / AusterePlanSolve / AustereReflection 之间切换。

Usage:
  python main.py
  python main.py --provider openrouter
  python main.py --stream
  python main.py --mcp --mcp-mode host --mcp-workspace /home/user/projects
"""

import argparse
import asyncio
import json
import logging
import os
import re
import shutil
import sys

from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.styles import Style
from wcwidth import wcswidth

from core.agent.austere_react import AustereReAct
from core.agent.austere_plan_solve import AusterePlanSolve
from core.agent.austere_reflection import AustereReflection
from core.tools import create_default_registry
from core.tools.base import ToolRegistry
from core.mcp.client import MCPToolManager
from core.mcp.config import create_default_configs, build_manager
from core.logger import setup_logging

setup_logging(level=logging.WARNING)

# ── shared config ──────────────────────────────────────────────────────────────────

DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
    "local": "Qwen3.6-27B",
}

ROLE_PROMPT = (
    "You are a helpful assistant with access to tools. "
    "Use the calculator for math, run_python for data analysis, "
    "and get_current_time when you need the current date/time. "
    "Always use tools when appropriate rather than guessing."
)

# ── styling ───────────────────────────────────────────────────────────────────────

_THINKING = "\033[2m\033[48;5;235m"
_RESET = "\033[0m"

_prompt_session: PromptSession | None = None
_ui_status = {
    "mode": "react",
    "provider": "",
    "model": "",
    "stream": False,
    "mcp": False,
}

_COMMAND_COMPLETER = WordCompleter(
    [
        "/help",
        "/exit",
        "/quit",
        "/mode react",
        "/mode plan",
        "/mode reflect",
        "/messages",
        "/clear",
        "/stats",
        "/clarify ",
        "/exec ",
        "/rounds ",
    ],
    ignore_case=True,
    sentence=True,
)

_UI_STYLE = Style.from_dict({
    "prompt": "ansigreen bold",
    "toolbar": "bg:#303030 #d0d0d0",
    "toolbar.key": "bg:#303030 #8be9fd",
    "toolbar.value": "bg:#303030 #ffffff bold",
    "border": "#5f87ff",
    "title": "#8be9fd bold",
    "muted": "#808080",
    "ok": "ansigreen bold",
    "warn": "ansiyellow bold",
    "error": "ansired bold",
    "phase": "ansimagenta bold",
    "event": "ansicyan bold",
    "tool": "ansiyellow",
    "reasoning": "#a0a0a0",
    "cmd": "ansigreen bold",
    "markdown.heading": "#8be9fd bold",
    "markdown.list.marker": "ansiyellow bold",
    "markdown.number": "ansiyellow bold",
    "markdown.quote": "#9ca3af italic",
    "markdown.code": "bg:#262626 #e6e6e6",
    "markdown.code.border": "#808080",
    "markdown.inline-code": "bg:#303030 #f1fa8c",
    "markdown.bold": "bold",
    "markdown.rule": "#5f87ff",
    "markdown.table.border": "#5f87ff",
    "markdown.table.header": "ansicyan bold",
    "markdown.table.cell": "#e6e6e6",
})


def _set_ui_status(**kwargs) -> None:
    _ui_status.update(kwargs)


def _bottom_toolbar():
    stream = "stream" if _ui_status["stream"] else "sync"
    tools = "mcp" if _ui_status["mcp"] else "local-tools"
    return [
        ("class:toolbar", " "),
        ("class:toolbar.key", "mode "),
        ("class:toolbar.value", _ui_status["mode"]),
        ("class:toolbar", "  "),
        ("class:toolbar.key", "provider "),
        ("class:toolbar.value", _ui_status["provider"]),
        ("class:toolbar", "  "),
        ("class:toolbar.key", "model "),
        ("class:toolbar.value", _ui_status["model"]),
        ("class:toolbar", "  "),
        ("class:toolbar.value", stream),
        ("class:toolbar", "  "),
        ("class:toolbar.value", tools),
        ("class:toolbar", "  Tab completes commands"),
    ]


def _make_prompt_session() -> PromptSession:
    return PromptSession(
        completer=_COMMAND_COMPLETER,
        history=InMemoryHistory(),
        auto_suggest=AutoSuggestFromHistory(),
        complete_while_typing=True,
        style=_UI_STYLE,
        bottom_toolbar=_bottom_toolbar,
    )


def _print_fragments(fragments) -> None:
    print_formatted_text(FormattedText(fragments), style=_UI_STYLE, end="")


def _term_width(default: int = 72) -> int:
    return max(56, min(96, shutil.get_terminal_size((default, 20)).columns - 2))


def _rule(char: str = "─", style: str = "class:border") -> str:
    return char * _term_width()


_INLINE_MARKDOWN_RE = re.compile(r"(`[^`]+`)|(\*\*[^*]+\*\*|__[^_]+__)")


def _inline_markdown_fragments(text: str, base_style: str = "") -> list[tuple[str, str]]:
    fragments: list[tuple[str, str]] = []
    pos = 0
    for match in _INLINE_MARKDOWN_RE.finditer(text):
        if match.start() > pos:
            fragments.append((base_style, text[pos:match.start()]))

        token = match.group(0)
        if token.startswith("`"):
            fragments.append(("class:markdown.inline-code", token[1:-1]))
        else:
            fragments.append(("class:markdown.bold", token[2:-2]))
        pos = match.end()

    if pos < len(text):
        fragments.append((base_style, text[pos:]))
    return fragments


def _display_width(text: str) -> int:
    width = wcswidth(text)
    return len(text) if width < 0 else width


def _strip_inline_markdown(text: str) -> str:
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return re.sub(r"\*\*([^*]+)\*\*|__([^_]+)__", lambda m: m.group(1) or m.group(2), text)


def _markdown_visible_len(text: str) -> int:
    return _display_width(_strip_inline_markdown(text))


def _clip_display_text(text: str, max_width: int) -> str:
    if _display_width(text) <= max_width:
        return text

    suffix = "..."
    limit = max(0, max_width - _display_width(suffix))
    clipped = ""
    width = 0
    for char in text:
        char_width = max(0, _display_width(char))
        if width + char_width > limit:
            break
        clipped += char
        width += char_width
    return clipped + suffix


def _preview_tool_value(value) -> str:
    if isinstance(value, str):
        collapsed = value.replace("\n", "\\n")
        if len(value) > 120 or "\n" in value:
            return f"<{len(value)} chars>"
        return _clip_display_text(collapsed, 48)
    if isinstance(value, (int, float, bool)) or value is None:
        return repr(value)
    if isinstance(value, list):
        return f"<list len={len(value)}>"
    if isinstance(value, dict):
        return f"<dict keys={len(value)}>"
    return _clip_display_text(str(value), 48)


def _format_tool_call(detail: str) -> str:
    match = re.match(r"^([A-Za-z_][\w.-]*)\((.*)\)$", detail, re.DOTALL)
    if not match:
        return _clip_display_text(detail.replace("\n", "\\n"), _term_width() - 16)

    name, raw_args = match.groups()
    try:
        args = json.loads(raw_args)
    except json.JSONDecodeError:
        raw_preview = raw_args.replace("\n", "\\n")
        return f"{name}({_clip_display_text(raw_preview, _term_width() - len(name) - 20)})"

    if not isinstance(args, dict):
        return f"{name}(<args>)"

    preferred_keys = {
        "read_file": ["path"],
        "write_file": ["path", "content"],
        "run_bash": ["command"],
        "run_python": ["code"],
        "calculate": ["expression"],
        "calculator": ["expression"],
        "text_count": ["text"],
        "regex_match": ["pattern", "text"],
        "json_parse": ["text"],
        "hash_text": ["text", "algorithm"],
        "date_math": ["date", "operation"],
        "get_current_time": ["format"],
    }
    keys = [key for key in preferred_keys.get(name, list(args.keys())) if key in args]
    if not keys:
        keys = list(args.keys())[:3]

    parts = [f"{key}={_preview_tool_value(args[key])}" for key in keys[:3]]
    omitted = max(0, len(args) - len(keys[:3]))
    if omitted:
        parts.append(f"+{omitted} more")
    return f"{name}({', '.join(parts)})"


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return "|" in stripped and not stripped.startswith("```")


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    if not _is_table_row(line):
        return False
    cells = _split_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.strip()) for cell in cells)


def _table_rule(widths: list[int], left: str, mid: str, right: str, fill: str = "─") -> str:
    return left + mid.join(fill * (width + 2) for width in widths) + right


def _plain_table_cell(cell: str) -> str:
    cell = re.sub(r"<br\s*/?>", "\n", cell, flags=re.IGNORECASE)
    return _strip_inline_markdown(cell)


def _wrap_display_text(text: str, width: int) -> list[str]:
    def split_long_token(token: str) -> list[str]:
        pieces: list[str] = []
        current = ""
        current_width = 0
        for char in token:
            char_width = max(0, _display_width(char))
            if current and current_width + char_width > width:
                pieces.append(current)
                current = char
                current_width = char_width
            else:
                current += char
                current_width += char_width
        if current:
            pieces.append(current)
        return pieces

    lines: list[str] = []
    for source_line in text.splitlines() or [""]:
        current = ""
        current_width = 0
        for token in re.findall(r"\s+|\S+", source_line):
            token = token if current else token.lstrip()
            if not token:
                continue

            token_width = _display_width(token)
            if token_width > width:
                for piece in split_long_token(token):
                    piece_width = _display_width(piece)
                    if current and current_width + piece_width > width:
                        lines.append(current.rstrip())
                        current = piece
                        current_width = piece_width
                    else:
                        current += piece
                        current_width += piece_width
                continue

            if current and current_width + token_width > width:
                lines.append(current.rstrip())
                current = token.lstrip()
                current_width = _display_width(current)
            else:
                current += token
                current_width += token_width
        lines.append(current.rstrip())
    return lines or [""]


def _table_widths(rows: list[list[str]]) -> list[int]:
    column_count = max(len(cells) for cells in rows)
    desired = [
        max(
            3,
            max(
                _display_width(part)
                for cells in rows
                for part in (_plain_table_cell(cells[i]).splitlines() if i < len(cells) else [""])
            ),
        )
        for i in range(column_count)
    ]

    available = max(column_count * 6, _term_width() - (3 * column_count + 1))
    if sum(desired) <= available:
        return desired

    min_width = min(10, max(4, available // column_count))
    widths = [min(width, min_width) for width in desired]
    remaining = available - sum(widths)
    while remaining > 0:
        grew = False
        for i, target in enumerate(desired):
            if remaining <= 0:
                break
            if widths[i] < target:
                widths[i] += 1
                remaining -= 1
                grew = True
        if not grew:
            break
    return widths


def _table_row_fragments(cells: list[str], widths: list[int], cell_style: str) -> list[tuple[str, str]]:
    wrapped_cells = [
        _wrap_display_text(_plain_table_cell(cells[i]) if i < len(cells) else "", width)
        for i, width in enumerate(widths)
    ]
    row_height = max(len(lines) for lines in wrapped_cells)

    fragments: list[tuple[str, str]] = []
    for row_index in range(row_height):
        fragments.append(("class:markdown.table.border", "│"))
        for width, lines in zip(widths, wrapped_cells):
            value = lines[row_index] if row_index < len(lines) else ""
            padding = max(0, width - _display_width(value))
            fragments.extend([
                ("", " "),
                (cell_style, value),
                (cell_style, " " * padding),
                ("", " "),
                ("class:markdown.table.border", "│"),
            ])
        fragments.append(("", "\n"))
    return fragments


def _code_block_fragments(lines: list[str], lang: str = "") -> list[tuple[str, str]]:
    label = f" code {lang} " if lang else " code "
    content_width = max([_display_width(label), 12, *(_display_width(line) for line in lines)], default=12)
    width = content_width + 2
    fragments: list[tuple[str, str]] = [
        ("class:markdown.code.border", "╭" + "─" + label + "─" * max(0, width - _display_width(label) - 1) + "╮"),
        ("", "\n"),
    ]
    for line in lines:
        padding = max(0, content_width - _display_width(line))
        fragments.extend([
            ("class:markdown.code.border", "│ "),
            ("class:markdown.code", line),
            ("class:markdown.code", " " * padding),
            ("class:markdown.code.border", " │"),
            ("", "\n"),
        ])
    fragments.extend([
        ("class:markdown.code.border", "╰" + "─" * width + "╯"),
        ("", "\n"),
    ])
    return fragments


def _close_code_fragments(state: dict) -> list[tuple[str, str]]:
    if not state.get("in_code"):
        return []
    state["in_code"] = False
    lines = state.pop("code_lines", [])
    lang = state.pop("code_lang", "")
    return _code_block_fragments(lines, lang)


def _table_fragments(rows: list[list[str]]) -> list[tuple[str, str]]:
    if not rows:
        return []

    widths = _table_widths(rows)

    fragments: list[tuple[str, str]] = [
        ("class:markdown.table.border", _table_rule(widths, "┌", "┬", "┐")),
        ("", "\n"),
    ]
    fragments.extend(_table_row_fragments(rows[0], widths, "class:markdown.table.header"))
    fragments.extend([
        ("class:markdown.table.border", _table_rule(widths, "├", "┼", "┤")),
        ("", "\n"),
    ])
    for row in rows[1:]:
        fragments.extend(_table_row_fragments(row, widths, "class:markdown.table.cell"))
    fragments.extend([
        ("class:markdown.table.border", _table_rule(widths, "└", "┴", "┘")),
        ("", "\n"),
    ])
    return fragments


def _flush_pending_table_fragments(state: dict) -> list[tuple[str, str]]:
    pending = state.pop("pending_table_header", None)
    if pending is None:
        return []
    return [*_inline_markdown_fragments(" | ".join(pending)), ("", "\n")]


def _close_table_fragments(state: dict) -> list[tuple[str, str]]:
    if not state.get("in_table"):
        return []
    rows = state.get("table_rows") or []
    state["in_table"] = False
    state["table_rows"] = []
    return _table_fragments(rows)


def _markdown_line_fragments(line: str, state: dict[str, bool]) -> list[tuple[str, str]]:
    stripped = line.strip()

    if stripped.startswith("```"):
        fragments = _flush_pending_table_fragments(state)
        fragments.extend(_close_table_fragments(state))
        if state.get("in_code", False):
            fragments.extend(_close_code_fragments(state))
        else:
            state["in_code"] = True
            state["code_lang"] = stripped.strip("`").strip()
            state["code_lines"] = []
        return fragments

    if state.get("in_code", False):
        state.setdefault("code_lines", []).append(line)
        return []

    if _is_table_separator(line) and state.get("pending_table_header"):
        header = state.pop("pending_table_header")
        state["in_table"] = True
        state["table_rows"] = [header]
        return []

    if _is_table_row(line):
        cells = _split_table_row(line)
        if state.get("in_table"):
            state.setdefault("table_rows", []).append(cells)
            return []

        fragments = _flush_pending_table_fragments(state)
        state["pending_table_header"] = cells
        return fragments

    fragments = _flush_pending_table_fragments(state)
    fragments.extend(_close_table_fragments(state))

    if not stripped:
        fragments.append(("", "\n"))
        return fragments

    if re.fullmatch(r"[-*_]{3,}", stripped):
        fragments.extend([("class:markdown.rule", _rule()), ("", "\n")])
        return fragments

    heading = re.match(r"^(#{1,6})\s+(.+)$", line)
    if heading:
        level = len(heading.group(1))
        prefix = "▸" if level > 2 else "◆"
        fragments.extend([
            ("class:markdown.heading", f"{prefix} "),
            *(_inline_markdown_fragments(heading.group(2), "class:markdown.heading")),
            ("", "\n"),
        ])
        return fragments

    quote = re.match(r"^>\s?(.*)$", line)
    if quote:
        fragments.extend([
            ("class:markdown.quote", "│ "),
            *(_inline_markdown_fragments(quote.group(1), "class:markdown.quote")),
            ("", "\n"),
        ])
        return fragments

    bullet = re.match(r"^(\s*)([-*+•])\s+(.+)$", line)
    if bullet:
        fragments.extend([
            ("", bullet.group(1)),
            ("class:markdown.list.marker", "• "),
            *(_inline_markdown_fragments(bullet.group(3))),
            ("", "\n"),
        ])
        return fragments

    numbered = re.match(r"^(\s*)(\d+)[.)]\s+(.+)$", line)
    if numbered:
        fragments.extend([
            ("", numbered.group(1)),
            ("class:markdown.number", f"{numbered.group(2)}. "),
            *(_inline_markdown_fragments(numbered.group(3))),
            ("", "\n"),
        ])
        return fragments

    fragments.extend([*_inline_markdown_fragments(line), ("", "\n")])
    return fragments


def _print_markdown(text: str) -> None:
    state = {"in_code": False, "in_table": False, "table_rows": []}
    for line in text.splitlines():
        _print_fragments(_markdown_line_fragments(line, state))
    _print_fragments(_close_code_fragments(state))
    _print_fragments(_flush_pending_table_fragments(state))
    _print_fragments(_close_table_fragments(state))
    if text.endswith("\n"):
        _print_fragments([("", "\n")])


_markdown_stream = {"buffer": "", "in_code": False, "in_table": False, "table_rows": [], "code_lines": [], "code_lang": ""}


def _reset_markdown_stream() -> None:
    _markdown_stream["buffer"] = ""
    _markdown_stream["in_code"] = False
    _markdown_stream["in_table"] = False
    _markdown_stream["table_rows"] = []
    _markdown_stream["code_lines"] = []
    _markdown_stream["code_lang"] = ""
    _markdown_stream.pop("pending_table_header", None)


def _render_markdown_delta(text: str) -> None:
    _markdown_stream["buffer"] += text
    while "\n" in _markdown_stream["buffer"]:
        line, rest = _markdown_stream["buffer"].split("\n", 1)
        _markdown_stream["buffer"] = rest
        _print_fragments(_markdown_line_fragments(line, _markdown_stream))


def _flush_markdown_stream() -> None:
    if _markdown_stream["buffer"]:
        _print_fragments(_markdown_line_fragments(_markdown_stream["buffer"], _markdown_stream))
        _markdown_stream["buffer"] = ""
    _print_fragments(_close_code_fragments(_markdown_stream))
    _print_fragments(_flush_pending_table_fragments(_markdown_stream))
    _print_fragments(_close_table_fragments(_markdown_stream))


def _print_result(title: str, result: str) -> None:
    _print_fragments([
        ("class:border", "\n" + _rule()),
        ("", "\n"),
        ("class:phase", title),
        ("", "\n"),
    ])
    _print_markdown(result)
    _print_fragments([("class:border", _rule()), ("", "\n")])


async def _read_prompt(prompt_text: str) -> str:
    """Read one interactive line with better wide-character editing support."""
    global _prompt_session
    if sys.stdin.isatty():
        if _prompt_session is None:
            _prompt_session = _make_prompt_session()
        return await _prompt_session.prompt_async(
            [("class:prompt", prompt_text)]
        )
    return await asyncio.to_thread(input, prompt_text)


def _on_event_styled(phase: str, event_type: str, detail: str):
    last_ev = getattr(_on_event_styled, "_last_event", None)
    is_delta = event_type in ("TextDelta", "ReasoningDelta")
    was_delta = last_ev in ("TextDelta", "ReasoningDelta")

    if last_ev == "TextDelta" and event_type != "TextDelta":
        _flush_markdown_stream()
    if (was_delta and not is_delta) or (was_delta and is_delta and event_type != last_ev):
        print()
    _on_event_styled._last_event = event_type

    if event_type == "TextDelta":
        _render_markdown_delta(detail)
    elif event_type == "ReasoningDelta":
        print(f"{_THINKING}{detail}{_RESET}", end="", flush=True)
    elif event_type == "Clarify":
        _print_fragments([
            ("class:border", "\n" + _rule()),
            ("", "\n"),
            ("class:phase", f"[{phase}] "),
            ("class:event", f"{event_type}: "),
            ("", detail),
            ("", "\n"),
            ("class:border", _rule()),
        ])
    elif event_type == "ClarifyAnswer":
        pass
    elif event_type in ("Plan", "Done", "Summary"):
        _print_fragments([
            ("", "\n"),
            ("class:phase", f"[{phase}] "),
            ("class:event", f"{event_type}: "),
            ("", detail),
        ])
    elif event_type == "Content":
        _print_fragments([
            ("", "\n"),
            ("class:phase", f"[{phase}] "),
            ("class:event", "Content:"),
            ("", "\n"),
        ])
        _print_markdown(detail)
    else:
        event_style = "class:tool" if event_type == "Tool Call" else "class:event"
        display_detail = _format_tool_call(detail) if event_type == "Tool Call" else detail
        _print_fragments([
            ("class:phase", f"[{phase}] "),
            (event_style, f"{event_type}: "),
            ("", display_detail),
            ("", "\n"),
        ])


async def _on_clarity(question: str) -> str:
    _print_fragments([
        ("class:border", "\n" + _rule()),
        ("", "\n"),
        ("class:warn", "Planner 需要澄清: "),
        ("", question),
        ("", "\n"),
        ("class:border", _rule()),
    ])
    try:
        return (await _read_prompt("Your answer> ")).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


# ── config ────────────────────────────────────────────────────────────────────────


def _resolve_config(provider: str, model: str | None) -> dict:
    provider = provider.lower()
    model_name = model or DEFAULT_MODELS[provider]

    if provider == "deepseek":
        api_key = os.getenv("DEEPSEEK_API_KEY")
    elif provider == "openrouter":
        api_key = os.getenv("OPENROUTER_API_KEY")
    elif provider == "local":
        api_key = "not-needed"
    else:
        print(f"[FATAL] Unknown provider: {provider}")
        sys.exit(1)

    if not api_key:
        print(f"[FATAL] {provider.upper()}_API_KEY not found in environment")
        sys.exit(1)

    llm_config: dict = {
        "provider": provider,
        "model_name": model_name,
        "api_key": api_key,
        "temperature": 0.3,
    }
    if provider == "openrouter":
        llm_config["base_url"] = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        llm_config["extra_body"] = {"reasoning": {"enabled": True}}
    elif provider == "deepseek":
        llm_config["base_url"] = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")

    return llm_config


# ── builders ──────────────────────────────────────────────────────────────────────


def _build_react(llm_config: dict, tools: ToolRegistry | MCPToolManager, max_iters: int) -> AustereReAct:
    return AustereReAct(
        name="austere-react",
        role_prompt=ROLE_PROMPT,
        tools=tools,
        llm_config=llm_config,
        max_iterations=max_iters,
    )


def _build_plan(llm_config: dict, tools: ToolRegistry | MCPToolManager) -> AusterePlanSolve:
    return AusterePlanSolve(
        name="austere-plan-solve",
        tools=tools,
        llm_config=llm_config,
    )


def _build_reflection(llm_config: dict, tools: ToolRegistry | MCPToolManager) -> AustereReflection:
    return AustereReflection(
        name="austere-reflection",
        tools=tools,
        llm_config=llm_config,
    )


# ── message printing ──────────────────────────────────────────────────────────────


def _print_memory(memory, title: str):
    _print_fragments([
        ("class:border", "\n" + _rule()),
        ("", "\n"),
        ("class:title", title),
    ])
    for i, m in enumerate(memory.messages):
        role = m["role"]
        content = m.get("content", "")
        if role == "tool":
            _print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:tool", f"tool id={m.get('tool_call_id')}: "),
                ("", content[:150]),
            ])
        elif role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            _print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:event", "assistant -> tool_calls: "),
                ("", str(names)),
            ])
        elif role == "assistant":
            _print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:event", "assistant: "),
                ("", content[:250]),
            ])
        elif role == "user":
            _print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:ok", "user: "),
                ("", content[:250]),
            ])
        elif role == "system":
            _print_fragments([
                ("class:muted", f"  [{i}] system: "),
                ("", content[:150]),
            ])


# ── mode handlers ─────────────────────────────────────────────────────────────────


async def run_react(agent: AustereReAct, user_input: str, stream: bool = False):
    _reset_markdown_stream()
    if stream:
        await agent.run_stream(user_input, on_event=_on_event_styled)
        _flush_markdown_stream()
    else:
        await agent.run(user_input, on_event=_on_event_styled)
    print()


async def run_plan(agent: AusterePlanSolve, user_input: str, max_clarify: int, max_exec: int, stream: bool = False):
    _reset_markdown_stream()
    if stream:
        result = await agent.run_stream(
            user_input,
            on_clarity=_on_clarity,
            on_event=_on_event_styled,
            max_clarify_rounds=max_clarify,
            max_executor_iterations=max_exec,
        )
    else:
        result = await agent.run(
            user_input,
            on_clarity=_on_clarity,
            on_event=_on_event_styled,
            max_clarify_rounds=max_clarify,
            max_executor_iterations=max_exec,
        )
    _flush_markdown_stream()
    _print_result("Result", result)


async def run_reflection(agent: AustereReflection, user_input: str, max_iters: int, rounds: int, stream: bool = False):
    _reset_markdown_stream()
    if stream:
        result = await agent.run_stream(
            user_input,
            on_event=_on_event_styled,
            max_iterations=max_iters,
            reflection_rounds=rounds,
        )
    else:
        result = await agent.run(
            user_input,
            on_event=_on_event_styled,
            max_iterations=max_iters,
            reflection_rounds=rounds,
        )
    _flush_markdown_stream()
    _print_result("Result", result)


# ── REPL ──────────────────────────────────────────────────────────────────────────


def _print_banner(agent_type: str, provider: str, model: str, mcp: bool = False, stream: bool = False):
    stream_info = " [stream]" if stream else ""
    mcp_info = " [MCP]" if mcp else ""
    width = _term_width()
    _print_fragments([
        ("class:border", "\n╭" + "─" * (width - 2) + "╮"),
        ("", "\n"),
        ("class:border", "│ "),
        ("class:title", f"Agentic Learn · {agent_type}{mcp_info}{stream_info}".ljust(width - 4)),
        ("class:border", " │"),
        ("", "\n"),
        ("class:border", "│ "),
        ("", f"Provider: {provider}    Model: {model}".ljust(width - 4)),
        ("class:border", " │"),
        ("", "\n"),
        ("class:border", "│ "),
        ("class:muted", "Type /help for commands, /exit to quit. Tab completes commands.".ljust(width - 4)),
        ("class:border", " │"),
        ("", "\n"),
        ("class:border", "╰" + "─" * (width - 2) + "╯"),
        ("", "\n"),
    ])


def _print_help(
    current_mode: str,
    max_clarify: int,
    max_exec: int,
    reflection_rounds: int,
):
    _print_fragments([
        ("class:border", "\n" + _rule()),
        ("", "\n"),
        ("class:title", "Commands"),
        ("", "\n"),
        ("class:cmd", "  /mode <react|plan|reflect>  "),
        ("", "切换 Agent 模式\n"),
        ("class:cmd", "  /exit, /quit                "),
        ("", "退出\n"),
    ])
    if current_mode == "react":
        _print_fragments([
            ("class:cmd", "  /messages                   "),
            ("", "打印对话历史\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空对话历史\n"),
            ("class:cmd", "  /stats                      "),
            ("", "打印 token 统计"),
        ])
    elif current_mode == "plan":
        _print_fragments([
            ("class:cmd", "  /messages                   "),
            ("", "打印 Plan / Executor / Summary 三个 memory\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空所有 memory\n"),
            ("class:cmd", "  /clarify N                  "),
            ("", f"设置最大澄清轮数 (当前: {max_clarify})\n"),
            ("class:cmd", "  /exec N                     "),
            ("", f"设置最大执行迭代数 (当前: {max_exec})"),
        ])
    elif current_mode == "reflect":
        _print_fragments([
            ("class:cmd", "  /messages                   "),
            ("", "打印 Generate / Critic / Improver 三个 memory\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空所有 memory\n"),
            ("class:cmd", "  /rounds N                   "),
            ("", f"设置反思轮数 (当前: {reflection_rounds})"),
        ])
    _print_fragments([("", "\n"), ("class:border", _rule()), ("", "\n")])


async def repl(provider: str, model: str | None, stream: bool = False,
               use_mcp: bool = False, mcp_mode: str = "sandbox",
               mcp_workspace: list[str] | None = None):
    model_name = model or DEFAULT_MODELS[provider]
    llm_config = _resolve_config(provider, model_name)
    current_mode = "react"
    max_iters = 10
    _set_ui_status(
        mode=current_mode,
        provider=provider,
        model=model_name,
        stream=stream,
        mcp=use_mcp,
    )

    agents: dict = {}
    max_clarify = 3
    max_exec = 20
    reflection_rounds = 2

    # ── tool setup ──
    mcp_manager: MCPToolManager | None = None
    tool_registry: ToolRegistry | None = None

    if use_mcp:
        configs = create_default_configs(mode=mcp_mode, workspace=mcp_workspace)
        mcp_manager = await build_manager(configs)
    else:
        tool_registry = create_default_registry()

    def _tools() -> ToolRegistry | MCPToolManager:
        if mcp_manager:
            return mcp_manager
        return tool_registry  # type: ignore

    def _get_agent(mode: str):
        if mode not in agents:
            tools = _tools()
            if mode == "react":
                agents[mode] = _build_react(llm_config, tools, max_iters)
            elif mode == "plan":
                agents[mode] = _build_plan(llm_config, tools)
            elif mode == "reflect":
                agents[mode] = _build_reflection(llm_config, tools)
        return agents[mode]

    _print_banner("AustereReAct", provider, model_name, mcp=use_mcp, stream=stream)

    try:
        while True:
            prompt_map = {"react": "You> ", "plan": "Task> ", "reflect": "Task> "}

            try:
                user_input = (await _read_prompt(prompt_map.get(current_mode, "> "))).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not user_input:
                continue

            # ── slash commands ──────────────────────────────────────────────

            if user_input.startswith("/"):
                parts = user_input.lower().split()
                cmd = parts[0]

                if cmd in ("/exit", "/quit"):
                    _print_fragments([("class:ok", "Goodbye!")])
                    break

                elif cmd == "/mode":
                    if len(parts) < 2 or parts[1] not in ("react", "plan", "reflect"):
                        _print_fragments([
                            ("class:warn", "Usage: "),
                            ("class:cmd", "/mode <react|plan|reflect> "),
                            ("", f"(current: {current_mode})\n"),
                        ])
                        continue
                    new_mode = parts[1]
                    if new_mode != current_mode:
                        current_mode = new_mode
                        _set_ui_status(mode=current_mode)
                        _print_banner(
                            {"react": "AustereReAct", "plan": "AusterePlanSolve", "reflect": "AustereReflection"}[current_mode],
                            provider, model_name, mcp=use_mcp, stream=stream,
                        )
                    else:
                        _print_fragments([
                            ("class:muted", f"Already in {current_mode} mode.\n")
                        ])
                    continue

                elif cmd == "/help":
                    _print_help(current_mode, max_clarify, max_exec, reflection_rounds)
                    continue

                # react-specific commands
                elif current_mode == "react":
                    agent = _get_agent("react")
                    if cmd == "/messages":
                        _print_fragments([
                            ("class:border", "\n" + _rule()),
                            ("", "\n"),
                            ("class:title", f"Messages ({len(agent.memory.messages)})"),
                        ])
                        for i, m in enumerate(agent.memory.messages):
                            role = m["role"]
                            content = m.get("content", "")
                            if role == "tool":
                                _print_fragments([
                                    ("class:muted", f"  [{i}] "),
                                    ("class:tool", f"tool id={m.get('tool_call_id')}: "),
                                    ("", content[:150]),
                                ])
                            elif role == "assistant" and m.get("tool_calls"):
                                names = [tc["function"]["name"] for tc in m["tool_calls"]]
                                args = [tc["function"]["arguments"] for tc in m["tool_calls"]]
                                _print_fragments([
                                    ("class:muted", f"  [{i}] "),
                                    ("class:event", "assistant -> tool_calls: "),
                                    ("", str(list(zip(names, args)))),
                                ])
                            elif role == "assistant":
                                reasoning = m.get("reasoning") or m.get("reasoning_content") or ""
                                if reasoning:
                                    _print_fragments([
                                        ("class:muted", f"  [{i}] "),
                                        ("class:event", "assistant "),
                                        ("class:reasoning", f"(reasoning: {reasoning[:150]}): "),
                                        ("", content[:200]),
                                    ])
                                else:
                                    _print_fragments([
                                        ("class:muted", f"  [{i}] "),
                                        ("class:event", "assistant: "),
                                        ("", content[:200]),
                                    ])
                            elif role == "user":
                                _print_fragments([
                                    ("class:muted", f"  [{i}] "),
                                    ("class:ok", "user: "),
                                    ("", content[:200]),
                                ])
                            elif role == "system":
                                _print_fragments([
                                    ("class:muted", f"  [{i}] system: "),
                                    ("", content[:150]),
                                ])
                        _print_fragments([("class:border", _rule()), ("", "\n")])
                        continue
                    elif cmd == "/clear":
                        agent.memory.messages = [agent.memory.messages[0]]
                        agent.memory.current_tokens = 0
                        _print_fragments([("class:ok", "Conversation cleared.\n")])
                        continue
                    elif cmd == "/stats":
                        mem = agent.memory
                        _print_fragments([
                            ("class:title", "Stats  "),
                            ("", f"Messages: {len(mem.messages)}  |  "),
                            ("", f"Tokens: {mem.current_tokens:,} / {mem.max_tokens:,}  "),
                            ("class:muted", f"({mem.get_usage_percent():.1f}%)\n"),
                        ])
                        continue

                # plan-specific commands
                elif current_mode == "plan":
                    agent = _get_agent("plan")
                    if cmd == "/messages":
                        _print_memory(agent.plan_memory, "Plan Memory")
                        _print_memory(agent.executor_memory, "Executor Memory")
                        _print_memory(agent.summary_memory, "Summary Memory")
                        print()
                        continue
                    elif cmd == "/clear":
                        agent.reset_memory()
                        _print_fragments([("class:ok", "All memories cleared.\n")])
                        continue
                    elif cmd == "/clarify":
                        if len(parts) > 1:
                            try:
                                max_clarify = int(parts[1])
                                _print_fragments([("class:ok", f"Max clarify rounds set to {max_clarify}\n")])
                            except ValueError:
                                _print_fragments([("class:error", f"Invalid number: {parts[1]}\n")])
                        else:
                            _print_fragments([("", f"Max clarify rounds: {max_clarify}\n")])
                        continue
                    elif cmd == "/exec":
                        if len(parts) > 1:
                            try:
                                max_exec = int(parts[1])
                                _print_fragments([("class:ok", f"Max executor iterations set to {max_exec}\n")])
                            except ValueError:
                                _print_fragments([("class:error", f"Invalid number: {parts[1]}\n")])
                        else:
                            _print_fragments([("", f"Max executor iterations: {max_exec}\n")])
                        continue

                # reflect-specific commands
                elif current_mode == "reflect":
                    agent = _get_agent("reflect")
                    if cmd == "/messages":
                        _print_memory(agent.generate_memory, "Generate Memory")
                        _print_memory(agent.critic_memory, "Critic Memory")
                        _print_memory(agent.improve_memory, "Improver Memory")
                        print()
                        continue
                    elif cmd == "/clear":
                        agent.reset_memory()
                        _print_fragments([("class:ok", "All memories cleared.\n")])
                        continue
                    elif cmd == "/rounds":
                        if len(parts) > 1:
                            try:
                                reflection_rounds = int(parts[1])
                                _print_fragments([("class:ok", f"Reflection rounds set to {reflection_rounds}\n")])
                            except ValueError:
                                _print_fragments([("class:error", f"Invalid number: {parts[1]}\n")])
                        else:
                            _print_fragments([("", f"Reflection rounds: {reflection_rounds}\n")])
                        continue

                _print_fragments([
                    ("class:error", f"Unknown command: {cmd}. "),
                    ("", "Type "),
                    ("class:cmd", "/help"),
                    ("", " for available commands.\n"),
                ])
                continue

            # ── run agent ────────────────────────────────────────────────────

            print()
            try:
                if current_mode == "react":
                    await run_react(_get_agent("react"), user_input, stream=stream)
                elif current_mode == "plan":
                    await run_plan(_get_agent("plan"), user_input, max_clarify, max_exec, stream=stream)
                elif current_mode == "reflect":
                    await run_reflection(_get_agent("reflect"), user_input, max_iters, reflection_rounds, stream=stream)
            except Exception as e:
                _print_fragments([("class:error", f"\n[ERROR] {e}\n")])
            print()
    finally:
        if mcp_manager:
            await mcp_manager.close()


# ── main ──────────────────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="Agentic Learn — 统一交互式 REPL")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--stream", action="store_true", help="Enable streaming output")
    parser.add_argument("--mcp", action="store_true", help="Use MCP tool servers instead of in-process ToolRegistry")
    parser.add_argument("--mcp-mode", default="sandbox", choices=["sandbox", "host"],
                        help="MCP tool mode: sandbox (safe tools only by default) or host (workspace-restricted)")
    parser.add_argument("--mcp-workspace", default=None,
                        help="Comma-separated allowed paths for MCP host mode (e.g. /home/user/projects,/tmp/sandbox)")
    args = parser.parse_args()

    workspace = None
    if args.mcp_workspace:
        workspace = [p.strip() for p in args.mcp_workspace.split(",") if p.strip()]

    asyncio.run(repl(
        args.provider, args.model, stream=args.stream,
        use_mcp=args.mcp, mcp_mode=args.mcp_mode, mcp_workspace=workspace,
    ))


if __name__ == "__main__":
    main()

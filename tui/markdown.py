"""Markdown-ish terminal rendering used by the REPL."""

import json
import re
import shutil

from prompt_toolkit import print_formatted_text
from prompt_toolkit.formatted_text import FormattedText
from wcwidth import wcswidth

from tui.style import UI_STYLE


def print_fragments(fragments) -> None:
    print_formatted_text(FormattedText(fragments), style=UI_STYLE, end="")


def term_width(default: int = 72) -> int:
    return max(56, min(96, shutil.get_terminal_size((default, 20)).columns - 2))


def rule(char: str = "─", style: str = "class:border") -> str:
    return char * term_width()


_INLINE_MARKDOWN_RE = re.compile(r"(`[^`]+`)|(\*\*[^*]+\*\*|__[^_]+__)")


def inline_markdown_fragments(text: str, base_style: str = "") -> list[tuple[str, str]]:
    fragments: list[tuple[str, str]] = []
    pos = 0
    for match in _INLINE_MARKDOWN_RE.finditer(text):
        if match.start() > pos:
            fragments.append((base_style, text[pos : match.start()]))

        token = match.group(0)
        if token.startswith("`"):
            fragments.append(("class:markdown.inline-code", token[1:-1]))
        else:
            fragments.append(("class:markdown.bold", token[2:-2]))
        pos = match.end()

    if pos < len(text):
        fragments.append((base_style, text[pos:]))
    return fragments


def display_width(text: str) -> int:
    width = wcswidth(text)
    return len(text) if width < 0 else width


def strip_inline_markdown(text: str) -> str:
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return re.sub(r"\*\*([^*]+)\*\*|__([^_]+)__", lambda m: m.group(1) or m.group(2), text)


def markdown_visible_len(text: str) -> int:
    return display_width(strip_inline_markdown(text))


def clip_display_text(text: str, max_width: int) -> str:
    if display_width(text) <= max_width:
        return text

    suffix = "..."
    limit = max(0, max_width - display_width(suffix))
    clipped = ""
    width = 0
    for char in text:
        char_width = max(0, display_width(char))
        if width + char_width > limit:
            break
        clipped += char
        width += char_width
    return clipped + suffix


def preview_tool_value(value) -> str:
    if isinstance(value, str):
        collapsed = value.replace("\n", "\\n")
        if len(value) > 120 or "\n" in value:
            return f"<{len(value)} chars>"
        return clip_display_text(collapsed, 48)
    if isinstance(value, (int, float, bool)) or value is None:
        return repr(value)
    if isinstance(value, list):
        return f"<list len={len(value)}>"
    if isinstance(value, dict):
        return f"<dict keys={len(value)}>"
    return clip_display_text(str(value), 48)


def format_tool_call(detail: str) -> str:
    match = re.match(r"^([A-Za-z_][\w.-]*)\((.*)\)$", detail, re.DOTALL)
    if not match:
        return clip_display_text(detail.replace("\n", "\\n"), term_width() - 16)

    name, raw_args = match.groups()
    try:
        args = json.loads(raw_args)
    except json.JSONDecodeError:
        raw_preview = raw_args.replace("\n", "\\n")
        return f"{name}({clip_display_text(raw_preview, term_width() - len(name) - 20)})"

    if not isinstance(args, dict):
        return f"{name}(<args>)"

    preferred_keys = {
        "read_file": ["path"],
        "write_file": ["path", "content"],
        "update_file": ["path", "old_text", "new_text"],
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

    parts = [f"{key}={preview_tool_value(args[key])}" for key in keys[:3]]
    omitted = max(0, len(args) - len(keys[:3]))
    if omitted:
        parts.append(f"+{omitted} more")
    return f"{name}({', '.join(parts)})"


def is_table_row(line: str) -> bool:
    stripped = line.strip()
    return "|" in stripped and not stripped.startswith("```")


def split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def is_table_separator(line: str) -> bool:
    if not is_table_row(line):
        return False
    cells = split_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.strip()) for cell in cells)


def table_rule(widths: list[int], left: str, mid: str, right: str, fill: str = "─") -> str:
    return left + mid.join(fill * (width + 2) for width in widths) + right


def plain_table_cell(cell: str) -> str:
    cell = re.sub(r"<br\s*/?>", "\n", cell, flags=re.IGNORECASE)
    return strip_inline_markdown(cell)


def wrap_display_text(text: str, width: int) -> list[str]:
    def split_long_token(token: str) -> list[str]:
        pieces: list[str] = []
        current = ""
        current_width = 0
        for char in token:
            char_width = max(0, display_width(char))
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

            token_width = display_width(token)
            if token_width > width:
                for piece in split_long_token(token):
                    piece_width = display_width(piece)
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
                current_width = display_width(current)
            else:
                current += token
                current_width += token_width
        lines.append(current.rstrip())
    return lines or [""]


def table_widths(rows: list[list[str]]) -> list[int]:
    column_count = max(len(cells) for cells in rows)
    desired = [
        max(
            3,
            max(
                display_width(part)
                for cells in rows
                for part in (plain_table_cell(cells[i]).splitlines() if i < len(cells) else [""])
            ),
        )
        for i in range(column_count)
    ]

    available = max(column_count * 6, term_width() - (3 * column_count + 1))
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


def table_row_fragments(cells: list[str], widths: list[int], cell_style: str) -> list[tuple[str, str]]:
    wrapped_cells = [
        wrap_display_text(plain_table_cell(cells[i]) if i < len(cells) else "", width) for i, width in enumerate(widths)
    ]
    row_height = max(len(lines) for lines in wrapped_cells)

    fragments: list[tuple[str, str]] = []
    for row_index in range(row_height):
        fragments.append(("class:markdown.table.border", "│"))
        for width, lines in zip(widths, wrapped_cells):
            value = lines[row_index] if row_index < len(lines) else ""
            padding = max(0, width - display_width(value))
            fragments.extend(
                [
                    ("", " "),
                    (cell_style, value),
                    (cell_style, " " * padding),
                    ("", " "),
                    ("class:markdown.table.border", "│"),
                ]
            )
        fragments.append(("", "\n"))
    return fragments


def code_block_fragments(lines: list[str], lang: str = "") -> list[tuple[str, str]]:
    label = f" code {lang} " if lang else " code "
    content_width = max([display_width(label), 12, *(display_width(line) for line in lines)], default=12)
    width = content_width + 2
    fragments: list[tuple[str, str]] = [
        ("class:markdown.code.border", "╭" + "─" + label + "─" * max(0, width - display_width(label) - 1) + "╮"),
        ("", "\n"),
    ]
    for line in lines:
        padding = max(0, content_width - display_width(line))
        fragments.extend(
            [
                ("class:markdown.code.border", "│ "),
                ("class:markdown.code", line),
                ("class:markdown.code", " " * padding),
                ("class:markdown.code.border", " │"),
                ("", "\n"),
            ]
        )
    fragments.extend(
        [
            ("class:markdown.code.border", "╰" + "─" * width + "╯"),
            ("", "\n"),
        ]
    )
    return fragments


def close_code_fragments(state: dict) -> list[tuple[str, str]]:
    if not state.get("in_code"):
        return []
    state["in_code"] = False
    lines = state.pop("code_lines", [])
    lang = state.pop("code_lang", "")
    return code_block_fragments(lines, lang)


def table_fragments(rows: list[list[str]]) -> list[tuple[str, str]]:
    if not rows:
        return []

    widths = table_widths(rows)

    fragments: list[tuple[str, str]] = [
        ("class:markdown.table.border", table_rule(widths, "┌", "┬", "┐")),
        ("", "\n"),
    ]
    fragments.extend(table_row_fragments(rows[0], widths, "class:markdown.table.header"))
    fragments.extend(
        [
            ("class:markdown.table.border", table_rule(widths, "├", "┼", "┤")),
            ("", "\n"),
        ]
    )
    for row in rows[1:]:
        fragments.extend(table_row_fragments(row, widths, "class:markdown.table.cell"))
    fragments.extend(
        [
            ("class:markdown.table.border", table_rule(widths, "└", "┴", "┘")),
            ("", "\n"),
        ]
    )
    return fragments


def flush_pending_table_fragments(state: dict) -> list[tuple[str, str]]:
    pending = state.pop("pending_table_header", None)
    if pending is None:
        return []
    return [*inline_markdown_fragments(" | ".join(pending)), ("", "\n")]


def close_table_fragments(state: dict) -> list[tuple[str, str]]:
    if not state.get("in_table"):
        return []
    rows = state.get("table_rows") or []
    state["in_table"] = False
    state["table_rows"] = []
    return table_fragments(rows)


def markdown_line_fragments(line: str, state: dict[str, bool]) -> list[tuple[str, str]]:
    stripped = line.strip()

    if stripped.startswith("```"):
        fragments = flush_pending_table_fragments(state)
        fragments.extend(close_table_fragments(state))
        if state.get("in_code", False):
            fragments.extend(close_code_fragments(state))
        else:
            state["in_code"] = True
            state["code_lang"] = stripped.strip("`").strip()
            state["code_lines"] = []
        return fragments

    if state.get("in_code", False):
        state.setdefault("code_lines", []).append(line)
        return []

    if is_table_separator(line) and state.get("pending_table_header"):
        header = state.pop("pending_table_header")
        state["in_table"] = True
        state["table_rows"] = [header]
        return []

    if is_table_row(line):
        cells = split_table_row(line)
        if state.get("in_table"):
            state.setdefault("table_rows", []).append(cells)
            return []

        fragments = flush_pending_table_fragments(state)
        state["pending_table_header"] = cells
        return fragments

    fragments = flush_pending_table_fragments(state)
    fragments.extend(close_table_fragments(state))

    if not stripped:
        fragments.append(("", "\n"))
        return fragments

    if re.fullmatch(r"[-*_]{3,}", stripped):
        fragments.extend([("class:markdown.rule", rule()), ("", "\n")])
        return fragments

    heading = re.match(r"^(#{1,6})\s+(.+)$", line)
    if heading:
        level = len(heading.group(1))
        prefix = "▸" if level > 2 else "◆"
        fragments.extend(
            [
                ("class:markdown.heading", f"{prefix} "),
                *(inline_markdown_fragments(heading.group(2), "class:markdown.heading")),
                ("", "\n"),
            ]
        )
        return fragments

    quote = re.match(r"^>\s?(.*)$", line)
    if quote:
        fragments.extend(
            [
                ("class:markdown.quote", "│ "),
                *(inline_markdown_fragments(quote.group(1), "class:markdown.quote")),
                ("", "\n"),
            ]
        )
        return fragments

    bullet = re.match(r"^(\s*)([-*+•])\s+(.+)$", line)
    if bullet:
        fragments.extend(
            [
                ("", bullet.group(1)),
                ("class:markdown.list.marker", "• "),
                *(inline_markdown_fragments(bullet.group(3))),
                ("", "\n"),
            ]
        )
        return fragments

    numbered = re.match(r"^(\s*)(\d+)[.)]\s+(.+)$", line)
    if numbered:
        fragments.extend(
            [
                ("", numbered.group(1)),
                ("class:markdown.number", f"{numbered.group(2)}. "),
                *(inline_markdown_fragments(numbered.group(3))),
                ("", "\n"),
            ]
        )
        return fragments

    fragments.extend([*inline_markdown_fragments(line), ("", "\n")])
    return fragments


def print_markdown(text: str) -> None:
    state = {"in_code": False, "in_table": False, "table_rows": []}
    for line in text.splitlines():
        print_fragments(markdown_line_fragments(line, state))
    print_fragments(close_code_fragments(state))
    print_fragments(flush_pending_table_fragments(state))
    print_fragments(close_table_fragments(state))
    if text.endswith("\n"):
        print_fragments([("", "\n")])


MARKDOWN_STREAM = {
    "buffer": "",
    "in_code": False,
    "in_table": False,
    "table_rows": [],
    "code_lines": [],
    "code_lang": "",
}


def reset_markdown_stream() -> None:
    MARKDOWN_STREAM["buffer"] = ""
    MARKDOWN_STREAM["in_code"] = False
    MARKDOWN_STREAM["in_table"] = False
    MARKDOWN_STREAM["table_rows"] = []
    MARKDOWN_STREAM["code_lines"] = []
    MARKDOWN_STREAM["code_lang"] = ""
    MARKDOWN_STREAM.pop("pending_table_header", None)


def render_markdown_delta(text: str) -> None:
    MARKDOWN_STREAM["buffer"] += text
    while "\n" in MARKDOWN_STREAM["buffer"]:
        line, rest = MARKDOWN_STREAM["buffer"].split("\n", 1)
        MARKDOWN_STREAM["buffer"] = rest
        print_fragments(markdown_line_fragments(line, MARKDOWN_STREAM))


def flush_markdown_stream() -> None:
    if MARKDOWN_STREAM["buffer"]:
        print_fragments(markdown_line_fragments(MARKDOWN_STREAM["buffer"], MARKDOWN_STREAM))
        MARKDOWN_STREAM["buffer"] = ""
    print_fragments(close_code_fragments(MARKDOWN_STREAM))
    print_fragments(flush_pending_table_fragments(MARKDOWN_STREAM))
    print_fragments(close_table_fragments(MARKDOWN_STREAM))

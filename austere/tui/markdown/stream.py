"""Conservative Markdown block splitter for streaming terminal output.

The splitter returns the largest prefix that is safe to render as a standalone
Markdown document. It deliberately prefers late commits over broken structure:
open fences, active lists, active tables, and active block quotes stay in the
tail until a clear terminating block appears.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class MarkdownCommit:
    text: str
    rest: str


@dataclass(frozen=True)
class _Line:
    text: str
    start: int
    end: int


_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})")
_HR_RE = re.compile(r"^ {0,3}(?:[-*_]\s*){3,}$")
_LIST_RE = re.compile(r"^( {0,3})(?:[-+*]|\d{1,9}[.)])\s+")
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
_TABLE_SEPARATOR_CELL_RE = re.compile(r":?-{3,}:?")


def split_committable_markdown(buffer: str) -> MarkdownCommit | None:
    """Split off a safely renderable Markdown prefix from ``buffer``.

    Returns ``None`` if no stable prefix is available yet.
    """
    lines = _complete_lines(buffer)
    if not lines:
        return None

    last_safe_end = 0
    i = 0
    while i < len(lines):
        line = lines[i]

        if not line.text.strip():
            last_safe_end = line.end
            i += 1
            continue

        result = _consume_block(lines, i)
        if result is None:
            break
        i, last_safe_end = result

    if last_safe_end <= 0:
        return None
    return MarkdownCommit(text=buffer[:last_safe_end], rest=buffer[last_safe_end:])


def split_markdown_blocks(buffer: str) -> list[str]:
    """Split committed Markdown into top-level blocks for per-block printing.

    Multi-line constructs (loose lists, fences, tables, block quotes) stay
    whole so their semantics survive independent rendering. An unterminated
    trailing block (the stream tail at hide time) is returned as-is.
    """
    lines = _all_lines(buffer)
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.text.strip():
            i += 1
            continue
        start = line.start
        result = _consume_block(lines, i)
        if result is None:
            blocks.append(buffer[start:])
            return blocks
        i, end = result
        blocks.append(buffer[start:end])
    return blocks


def is_structural_block(text: str) -> bool:
    """Classify explicit structural blocks, excluding ordinary paragraphs.

    This classification does not control spacing: paragraph boundaries also
    retain a separating blank line in the display layer.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    first = lines[0]
    if _HEADING_RE.match(first):
        return True
    if _is_fence_start(first) or _is_list_item(first) or _is_blockquote(first) or _is_hr(first):
        return True
    return len(lines) >= 2 and _is_table_row(first) and _is_table_separator(lines[1])


def _consume_block(lines: list[_Line], i: int) -> tuple[int, int] | None:
    line = lines[i]
    if _is_fence_start(line.text):
        return _consume_fence(lines, i)
    if _is_table_start(lines, i):
        return _consume_table(lines, i)
    if _is_list_item(line.text):
        return _consume_list(lines, i)
    if _is_blockquote(line.text):
        return _consume_blockquote(lines, i)
    if _is_hr(line.text):
        return _consume_single_line_block(lines, i)
    return _consume_paragraph(lines, i)


def _complete_lines(buffer: str) -> list[_Line]:
    lines: list[_Line] = []
    pos = 0
    for raw in buffer.splitlines(keepends=True):
        end = pos + len(raw)
        if not raw.endswith("\n"):
            break
        lines.append(_Line(raw, pos, end))
        pos = end
    return lines


def _all_lines(buffer: str) -> list[_Line]:
    """Like _complete_lines, but keeps a trailing line without a newline."""
    lines: list[_Line] = []
    pos = 0
    for raw in buffer.splitlines(keepends=True):
        end = pos + len(raw)
        lines.append(_Line(raw, pos, end))
        pos = end
    return lines


def _consume_single_line_block(lines: list[_Line], i: int) -> tuple[int, int]:
    end = lines[i].end
    i += 1
    while i < len(lines) and not lines[i].text.strip():
        end = lines[i].end
        i += 1
    return i, end


def _consume_paragraph(lines: list[_Line], i: int) -> tuple[int, int] | None:
    end = lines[i].end
    i += 1
    while i < len(lines):
        stripped = lines[i].text.strip()
        end = lines[i].end
        i += 1
        if not stripped:
            while i < len(lines) and not lines[i].text.strip():
                end = lines[i].end
                i += 1
            return i, end
    return None


def _consume_fence(lines: list[_Line], i: int) -> tuple[int, int] | None:
    match = _FENCE_RE.match(lines[i].text.rstrip("\n"))
    if match is None:
        return None
    fence = match.group(2)
    fence_char = fence[0]
    fence_len = len(fence)
    close_re = re.compile(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}\s*$")

    i += 1
    while i < len(lines):
        if close_re.match(lines[i].text.rstrip("\n")):
            end = lines[i].end
            i += 1
            while i < len(lines) and not lines[i].text.strip():
                end = lines[i].end
                i += 1
            return i, end
        i += 1
    return None


def _consume_table(lines: list[_Line], i: int) -> tuple[int, int] | None:
    end = lines[i + 1].end
    i += 2
    while i < len(lines) and _is_table_row(lines[i].text):
        end = lines[i].end
        i += 1

    if i < len(lines):
        while i < len(lines) and not lines[i].text.strip():
            end = lines[i].end
            i += 1
        return i, end
    return None


def _consume_list(lines: list[_Line], i: int) -> tuple[int, int] | None:
    first = _LIST_RE.match(lines[i].text)
    if first is None:
        return None
    marker_indent = len(first.group(1))
    end = lines[i].end
    i += 1

    while i < len(lines):
        line = lines[i].text
        stripped = line.strip()
        if not stripped:
            end = lines[i].end
            i += 1
            continue
        if _is_list_item(line):
            end = lines[i].end
            i += 1
            continue
        if _leading_spaces(line) >= marker_indent + 2:
            end = lines[i].end
            i += 1
            continue
        return i, end
    return None


def _consume_blockquote(lines: list[_Line], i: int) -> tuple[int, int] | None:
    end = lines[i].end
    i += 1
    had_blank = False
    while i < len(lines):
        line = lines[i].text
        stripped = line.strip()
        if not stripped:
            end = lines[i].end
            had_blank = True
            i += 1
            continue
        if _is_blockquote(line):
            end = lines[i].end
            had_blank = False
            i += 1
            continue
        if not had_blank:
            end = lines[i].end
            i += 1
            continue
        return i, end
    return (i, end) if had_blank else None


def _is_fence_start(line: str) -> bool:
    return _FENCE_RE.match(line.rstrip("\n")) is not None


def _is_hr(line: str) -> bool:
    return _HR_RE.match(line.strip()) is not None


def _is_list_item(line: str) -> bool:
    return _LIST_RE.match(line) is not None


def _is_blockquote(line: str) -> bool:
    return bool(re.match(r"^ {0,3}>", line))


def _is_table_start(lines: list[_Line], i: int) -> bool:
    return i + 1 < len(lines) and _is_table_row(lines[i].text) and _is_table_separator(lines[i + 1].text)


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "|" in stripped and not _is_fence_start(stripped)


def _is_table_separator(line: str) -> bool:
    if not _is_table_row(line):
        return False
    cells = _split_table_row(line)
    return bool(cells) and all(_TABLE_SEPARATOR_CELL_RE.fullmatch(cell.strip()) for cell in cells)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _leading_spaces(line: str) -> int:
    return len(line) - len(line.lstrip(" "))

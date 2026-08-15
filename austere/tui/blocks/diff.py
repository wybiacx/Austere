"""review diff 的解析、行内强调与渲染（git 风格带行号、着色的审阅视图）。"""

from __future__ import annotations

import difflib
import re

from rich.console import Group, RenderableType
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from austere.tui import messages
from austere.tui.layout import omitted_more_note

_DIFF_TOKEN_RE = re.compile(r"\w+|\s+|[^\w\s]+", re.UNICODE)
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _parse_unified_rows(diff_text: str) -> list[tuple[str, str, str, str]]:
    """Parse a unified diff into (old_no, new_no, sign, text) rows.

    `sign` is "+", "-", " " (context) or "gap" (hunk boundary marker). Line
    numbers come from the hunk headers, so they are the real file line numbers.
    """
    rows: list[tuple[str, str, str, str]] = []
    old_no = new_no = 0
    in_hunk = False
    for line in diff_text.splitlines():
        if line.startswith("@@"):
            match = _HUNK_RE.match(line)
            if match:
                if rows:
                    rows.append(("", "", "gap", ""))
                old_no, new_no = int(match.group(1)), int(match.group(2))
                in_hunk = True
            continue
        if not in_hunk or line.startswith(("--- ", "+++ ")):
            continue
        if line.startswith("+"):
            rows.append(("", str(new_no), "+", line[1:]))
            new_no += 1
        elif line.startswith("-"):
            rows.append((str(old_no), "", "-", line[1:]))
            old_no += 1
        else:
            text = line[1:] if line.startswith(" ") else line
            rows.append((str(old_no), str(new_no), " ", text))
            old_no += 1
            new_no += 1
    return rows


def _line_no(old_no: str, new_no: str, sign: str) -> str:
    """Single-column line number: old number for removals, new number otherwise."""
    return old_no if sign == "-" else new_no


def _capped_diff_rows(
    rows: list[tuple[str, str, str, str]], cap: int | None
) -> tuple[list[tuple[int, tuple[str, str, str, str]]], int]:
    """Select the rows a capped diff render shows, as (original_index, row).

    Plain prefix truncation is wrong for the whole-file-rewrite shape a
    write_file overwrite produces: the unified diff lists every "-" row before
    every "+" row, so the first `cap` rows would be deletions only, hiding the
    written content entirely. When the prefix window has no addition but the
    diff has one, the budget is split — head of the deletions, a gap marker,
    head of the additions. Original indexes key `_diff_emphasis_spans`, which
    is computed over the full row list. Returns (shown, omitted_row_count);
    the synthetic gap marker carries index -1 and is not counted as shown.
    """
    indexed = list(enumerate(rows))
    if cap is None or len(rows) <= cap:
        return indexed, 0
    prefix = indexed[:cap]
    first_plus = next((index for index, (_, _, sign, _) in indexed if sign == "+"), None)
    if first_plus is None or any(row[2] == "+" for _, row in prefix):
        return prefix, len(rows) - cap
    head_budget = cap // 2
    tail = indexed[first_plus : first_plus + cap - head_budget]
    shown = indexed[:head_budget] + [(-1, ("", "", "gap", ""))] + tail
    return shown, len(rows) - head_budget - len(tail)


def render_review_diff(diff_text: str, cap: int | None = None, lang: str = "text") -> RenderableType:
    """Render a unified diff as a line-numbered, color-coded review (git-style).

    One gutter column holds the line number; removed lines are red and show the
    old number, added lines are green and show the new number. The approval
    panel and update_file results render uncapped (the review surface must show
    the whole change, and targeted edits stay small); write_file result blocks
    pass a cap and rely on the journal / the file on disk for the full change.
    """
    rows = _parse_unified_rows(diff_text)
    if not rows:
        return Text(messages.text("blocks.diff.no_textual_diff"), style="muted")
    emphasis_spans = _diff_emphasis_spans(rows)
    width = max(1, *(len(_line_no(old, new, sign)) for old, new, sign, _ in rows))
    shown, omitted = _capped_diff_rows(rows, cap)
    table = Table.grid(padding=(0, 1), expand=True)
    table.add_column(width=width, justify="right", no_wrap=True)
    table.add_column(width=1, no_wrap=True)
    table.add_column(ratio=1, overflow="fold")
    for index, (old_no, new_no, sign, text) in shown:
        if sign == "gap":
            table.add_row(Text("⋮", style="diff.gap"), Text(""), Text(""))
            continue
        body_style = {"+": "diff.add", "-": "diff.remove"}.get(sign, "diff.context")
        gutter_style = {"+": "diff.add.gutter", "-": "diff.remove.gutter"}.get(sign, "muted")
        row_style = body_style if sign in {"+", "-"} else None
        body = _highlight_diff_text(text, lang)
        emphasis_style = {"+": "diff.add.emphasis", "-": "diff.remove.emphasis"}.get(sign)
        if emphasis_style:
            for start, end in emphasis_spans.get(index, ()):
                body.stylize(emphasis_style, start, end)
        table.add_row(
            Text(_line_no(old_no, new_no, sign), style=gutter_style),
            Text(sign, style=body_style),
            body,
            style=row_style,
        )
    if omitted > 0:
        return Group(table, Text(omitted_more_note(omitted, noun="diff line"), style="muted"))
    return table


def _diff_emphasis_spans(rows: list[tuple[str, str, str, str]]) -> dict[int, list[tuple[int, int]]]:
    spans: dict[int, list[tuple[int, int]]] = {}
    index = 0
    while index < len(rows):
        sign = rows[index][2]
        if sign not in {"+", "-"}:
            index += 1
            continue

        block_start = index
        while index < len(rows) and rows[index][2] in {"+", "-"}:
            index += 1
        changed = list(enumerate(rows[block_start:index], start=block_start))
        removals = [(row_index, text) for row_index, (_, _, row_sign, text) in changed if row_sign == "-"]
        additions = [(row_index, text) for row_index, (_, _, row_sign, text) in changed if row_sign == "+"]
        if not removals or not additions:
            for row_index, (_, _, _, text) in changed:
                if text:
                    spans.setdefault(row_index, []).append((0, len(text)))
            continue

        pair_count = min(len(removals), len(additions))
        for offset in range(pair_count):
            old_index, old_text = removals[offset]
            new_index, new_text = additions[offset]
            old_spans, new_spans = _changed_text_spans(old_text, new_text)
            if old_spans:
                spans[old_index] = old_spans
            if new_spans:
                spans[new_index] = new_spans
        for row_index, text in removals[pair_count:] + additions[pair_count:]:
            if text:
                spans.setdefault(row_index, []).append((0, len(text)))
    return spans


def _changed_text_spans(old_text: str, new_text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    old_spans: list[tuple[int, int]] = []
    new_spans: list[tuple[int, int]] = []
    old_tokens = _diff_tokens(old_text)
    new_tokens = _diff_tokens(new_text)
    matcher = difflib.SequenceMatcher(
        a=[token for token, _, _ in old_tokens],
        b=[token for token, _, _ in new_tokens],
        autojunk=False,
    )
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        old_spans.extend(_token_spans(old_tokens, old_start, old_end))
        new_spans.extend(_token_spans(new_tokens, new_start, new_end))
    return _merge_spans(old_spans), _merge_spans(new_spans)


def _diff_tokens(text: str) -> list[tuple[str, int, int]]:
    return [(match.group(0), match.start(), match.end()) for match in _DIFF_TOKEN_RE.finditer(text)]


def _token_spans(tokens: list[tuple[str, int, int]], start: int, end: int) -> list[tuple[int, int]]:
    selected = tokens[start:end]
    if not selected:
        return []
    non_space = [(token_start, token_end) for token, token_start, token_end in selected if not token.isspace()]
    if non_space:
        return non_space
    return [(selected[0][1], selected[-1][2])]


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
            continue
        previous_start, previous_end = merged[-1]
        merged[-1] = (previous_start, max(previous_end, end))
    return merged


def _highlight_diff_text(text: str, lang: str) -> Text:
    if not text:
        return Text("")
    if lang == "text":
        return Text(text)
    highlighted = Syntax(
        text,
        lang,
        theme="ansi_dark",
        background_color=None,
        line_numbers=False,
        word_wrap=True,
    ).highlight(text)
    if highlighted.plain.endswith("\n"):
        highlighted.rstrip_end(1)
    return highlighted

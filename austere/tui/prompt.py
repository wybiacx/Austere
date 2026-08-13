"""Reusable prompt_toolkit pieces shared by TerminalAdapter.

Only data and stateless helpers live here. Session lifecycle, key bindings,
and the read/select entry points belong to TerminalAdapter so they can hold
per-session state instead of module globals.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.completion import Completer, WordCompleter
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import AnyFormattedText, to_formatted_text
from prompt_toolkit.history import FileHistory, History, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from austere.tui.layout import ELLIPSIS, LABEL_SEP
from austere.tui.theme import GLYPHS, PALETTE

INPUT_HISTORY_PATH = Path.home() / ".austere" / "input_history"
_INPUT_HISTORY_MAX_ENTRIES = 1000


def create_input_history(path: Path | None = None, max_entries: int = _INPUT_HISTORY_MAX_ENTRIES) -> History:
    """Cross-session prompt history persisted under ~/.austere.

    Hardening for pasted secrets: the file is kept private (0600 regardless of
    umask), retention is bounded to the newest ``max_entries`` at startup, and
    the shell ``ignorespace`` convention applies — a line starting with a space
    is never recorded. Falls back to in-memory history when the directory is
    unusable (read-only home, sandboxed environments).
    """
    target = path or INPUT_HISTORY_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(mode=0o600, exist_ok=True)
        target.chmod(0o600)  # tighten files created before this hardening
    except OSError:
        return InMemoryHistory()
    _trim_history_entries(target, max_entries)
    return _PersistentInputHistory(str(target))


class _PersistentInputHistory(FileHistory):
    """FileHistory with the ``ignorespace`` escape hatch for sensitive input."""

    def append_string(self, string: str) -> None:
        if string.startswith(" "):
            return
        super().append_string(string)


def _trim_history_entries(path: Path, max_entries: int) -> None:
    """Bound retention: keep only the newest entries; degrade silently."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except OSError:
        return
    # FileHistory entries start with a "# timestamp" comment line.
    starts = [index for index, line in enumerate(lines) if line.startswith("#")]
    if len(starts) <= max_entries:
        return
    try:
        path.write_text("".join(lines[starts[-max_entries] :]), encoding="utf-8")
    except OSError:
        return


_V2_COMMANDS = [
    "/help",
    "/exit",
    "/quit",
    "/messages",
    "/attach",
    "/clear",
    "/stats",
    "/compact",
    "/summary",
    "/approval",
    "@planner",
    "/plan",
    "/tools",
    "/skill",
    "/save",
    "/runs",
    "/checkpoints",
    "/rollback",
    "/resume",
    "/delete-run",
    "/prune-runs",
]


PROMPT_STYLE = Style.from_dict(
    {
        "": "bg:default",
        # Live input arrow: white (the transcript echoes it in dim gray instead).
        "prompt": "ansiwhite bold",
        "muted": PALETTE["muted"],
        # 选择菜单统一走 ask_user_question 向导的灰/白配色（无 accent 橙）：
        # 聚焦项/标题/光标读白，未选中项与提示读灰，靠明度对比引导视线。
        # 不指定背景 = 用终端默认背景。
        "menu": "bg:default noreverse noinherit",
        "menu.title": "ansiwhite bold bg:default noreverse noinherit",
        "menu.selected": "ansiwhite bold bg:default noreverse noinherit",
        "menu.item": f"{PALETTE['muted']} bg:default noreverse noinherit",
        "menu.marker": "ansiwhite bold bg:default noreverse noinherit",
        "menu.hint": f"{PALETTE['muted']} bg:default noreverse noinherit",
        # ask_user_question wizard: a plain gray/white scheme (no accent orange).
        # Focused row / title / current step read white; everything else is gray.
        "wizard.title": "ansiwhite bold bg:default noreverse noinherit",
        "wizard.active": "ansiwhite bold bg:default noreverse noinherit",
        "wizard.item": f"{PALETTE['muted']} bg:default noreverse noinherit",
        "wizard.hint": f"{PALETTE['muted']} bg:default noreverse noinherit",
        "selected": f"{PALETTE['accent']} bold bg:default noreverse noinherit",
        # Persistent status row: the approval mode leads, color-coded per mode;
        # the model is always a dim gray so the mode carries the eye. Separators
        # recede to `subtle` (the rule color) as quiet structure.
        # Colors: green (manual, human-gated) and red (auto, full autonomy)
        # anchor the ends; auto_edits takes a cool teal (a cousin of the safe
        # green). No yellow/orange on the MODE chip — the context gauge owns
        # amber (see toolbar.ctx.* below), and the two vocabularies stay apart:
        # green/teal/red = the autonomy you toggle, gray/amber/red = the budget
        # that drifts on its own.
        "toolbar.mode.manual": f"{PALETTE['success']} bold",
        "toolbar.mode.auto_edits": f"{PALETTE['mode_auto_edits']} bold",
        "toolbar.mode.full_auto": f"{PALETTE['danger']} bold",
        "toolbar.model": PALETTE["muted"],
        "toolbar.key": PALETTE["subtle"],
        "toolbar.value": "ansiwhite bold",
        "toolbar.sep": PALETTE["subtle"],
        "toolbar.hint": "ansiwhite",
        # Background-task chips. Unfocused they read as quiet state (same gray
        # as the model); the focused one takes the theme's low-key highlight
        # background (theme.py `user_message` is the same vocabulary) so keyboard
        # focus is legible without introducing a new accent color to the row.
        "toolbar.chip": PALETTE["muted"],
        "toolbar.chip.focused": "ansiwhite bold bg:#2a2622 noreverse noinherit",
        # Execution status row + streaming tool-output tail (the live region).
        "toolbar.spinner": f"{PALETTE['accent']} bold",
        # The turning spinner glyph on the exec row: a quiet dark anchor while
        # the light sweeps the text beside it (see adapter._execution_row).
        "toolbar.spinner.dim": PALETTE["subtle"],
        "toolbar.done": f"{PALETTE['success']} bold",
        "toolbar.canceled": f"{PALETTE['warning']} bold",
        "toolbar.status": PALETTE["muted"],
        "toolbar.tool.line": PALETTE["muted"],
        # Horizontal rules bracketing the persistent input box.
        "rule": f"{PALETTE['subtle']} noreverse noinherit",
        # Queued type-ahead lines shown above the input box.
        "pending.marker": f"{PALETTE['accent']} noreverse noinherit",
        "pending": f"{PALETTE['muted']} noreverse noinherit",
        # Context gauge. Three levels, each a distinct hue AND weight so the row
        # escalates twice over: quiet gray while there is room, amber once the
        # end is in sight, red once compaction is actually dropping content.
        # `calm` is deliberately as dim as `toolbar.model` — at low usage the
        # gauge should read as texture, not as a number demanding attention.
        "toolbar.ctx.empty": PALETTE["subtle"],
        "toolbar.ctx.calm": PALETTE["muted"],
        "toolbar.ctx.warn": f"{PALETTE['warning']} bold",
        "toolbar.ctx.danger": f"{PALETTE['danger']} bold",
        # 关键：覆盖 prompt_toolkit 自带的默认背景反色。
        # bottom-toolbar 默认是 'reverse'，会在深色终端上变白底。
        # completion-menu 默认是 lightgray 底，需要彻底清掉。
        "bottom-toolbar": "noreverse noinherit",
        "bottom-toolbar.text": "noreverse noinherit",
        "completion-menu": "noinherit",
        "completion-menu.completion": "noinherit",
        "completion-menu.completion.current": "ansiyellow bold noinherit",
        "completion-menu.meta.completion": "noinherit",
        "completion-menu.meta.completion.current": "ansiyellow noinherit",
        "auto-suggestion": "ansibrightblack",
    }
)


class V2CommandCompleter(Completer):
    def get_completions(self, document, complete_event):
        completer = WordCompleter(_V2_COMMANDS, ignore_case=True, sentence=True)
        yield from completer.get_completions(document, complete_event)


def _build_select_app(
    title: str,
    choices: list[tuple[str, str]],
    default_index: int = 0,
    *,
    on_cycle_approval_mode: Callable[[], bool] | None = None,
    cancel_hint: str = "cancel",
    erase_when_done: bool = True,
    show_hint: bool = True,
    leading_blank: bool = False,
    header: AnyFormattedText | None = None,
    page_size: int | None = None,
    input=None,
    output=None,
) -> Application[str | None]:
    """Build an arrow-key select menu.

    `on_cycle_approval_mode` is invoked when the user presses Shift+Tab. When
    it returns True (i.e. the new approval mode covers the current tool), the
    menu exits with "approve" so the in-flight tool approval is granted in one
    keystroke. When None, Shift+Tab is not bound.

    `header` is transient context rendered above the menu inside the same
    dynamic region (e.g. an approval panel), erased together with the menu on
    exit. Pass prompt_toolkit formatted text — Rich content goes through
    `ANSI(...)` first.
    """
    selected = max(0, min(default_index, len(choices) - 1))
    effective_page_size = page_size if page_size is not None and page_size > 0 and len(choices) > page_size else None
    max_digit_count = min(effective_page_size or len(choices), 9)
    kb = KeyBindings()

    def _page_count() -> int:
        if effective_page_size is None:
            return 1
        return (len(choices) + effective_page_size - 1) // effective_page_size

    def _page_index() -> int:
        if effective_page_size is None:
            return 0
        return selected // effective_page_size

    def _visible_range() -> tuple[int, int]:
        if effective_page_size is None:
            return 0, len(choices)
        start = _page_index() * effective_page_size
        return start, min(start + effective_page_size, len(choices))

    def _visible_choices() -> list[tuple[int, tuple[str, str]]]:
        start, end = _visible_range()
        return list(enumerate(choices[start:end], start=start))

    def get_fragments() -> AnyFormattedText:
        fragments: list[tuple[str, str]] = []
        if leading_blank:
            fragments.append(("", "\n"))
        if header is not None:
            fragments.append(("", "\n"))
            fragments.extend(to_formatted_text(header))
            fragments.append(("", "\n\n"))
        if title:
            # An empty title packs the options right under the header — the
            # header already tells the user a decision is being asked for.
            fragments.extend(
                [
                    ("class:menu.title", f"  {title}\n"),
                    ("", "\n"),
                ]
            )
        visible_choices = _visible_choices()
        for i, (_value, label) in visible_choices:
            if i == selected:
                fragments.append(("class:menu.marker", f"  {GLYPHS['menu_cursor']} "))
                fragments.append(("class:menu.selected", f" {label} "))
            else:
                fragments.append(("class:muted", "    "))
                fragments.append(("class:menu.item", f" {label} "))
            fragments.append(("", "\n"))
        if show_hint:
            fragments.append(("", "\n"))
            digit_count = min(len(visible_choices), 9)
            confirm_keys = f"1-{digit_count} / Enter" if digit_count > 1 else "Enter"
            parts = [f"{confirm_keys} confirm"]
            if effective_page_size is not None:
                parts.append(f"←/→ page {_page_index() + 1}/{_page_count()}")
            if on_cycle_approval_mode is not None:
                parts.append("Shift+Tab mode")
            parts.append(f"Esc {cancel_hint}")
            fragments.append(("class:menu.hint", "  " + LABEL_SEP.join(parts)))
        return fragments

    control = FormattedTextControl(get_fragments, focusable=True)

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal selected
        start, end = _visible_range()
        selected = end - 1 if selected <= start else selected - 1
        event.app.invalidate()

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal selected
        start, end = _visible_range()
        selected = start if selected >= end - 1 else selected + 1
        event.app.invalidate()

    @kb.add("left")
    def _previous_page(event):
        nonlocal selected
        if effective_page_size is None or _page_index() == 0:
            return
        offset = selected % effective_page_size
        selected = max(0, (_page_index() - 1) * effective_page_size + offset)
        event.app.invalidate()

    @kb.add("right")
    def _next_page(event):
        nonlocal selected
        if effective_page_size is None or _page_index() >= _page_count() - 1:
            return
        offset = selected % effective_page_size
        next_start = (_page_index() + 1) * effective_page_size
        selected = min(next_start + offset, len(choices) - 1)
        event.app.invalidate()

    @kb.add("enter")
    def _confirm(event):
        event.app.exit(result=choices[selected][0])

    @kb.add("c-c")
    @kb.add("escape")
    def _cancel(event):
        event.app.exit(result=None)

    # Digit keys pick the numbered option directly (one keystroke to confirm).
    for digit_index in range(max_digit_count):

        @kb.add(str(digit_index + 1))
        def _pick(event, index=digit_index):
            visible = _visible_choices()
            if index >= len(visible):
                return
            event.app.exit(result=visible[index][1][0])

    if on_cycle_approval_mode is not None:

        @kb.add("s-tab")
        def _toggle(event):
            if on_cycle_approval_mode():
                event.app.exit(result="approve")
            else:
                event.app.invalidate()

    return Application(
        layout=Layout(Window(content=control, always_hide_cursor=True, style="class:menu")),
        key_bindings=kb,
        style=PROMPT_STYLE,
        full_screen=False,
        erase_when_done=erase_when_done,
        input=input,
        output=output,
    )


def _build_question_wizard_app(
    questions: list[dict],
    *,
    erase_when_done: bool = True,
    input=None,
    output=None,
) -> Application[list[tuple[list[str], str]] | None]:
    """A single live wizard spanning every ask_user_question question.

    ``questions`` are presentational view structs, one per question::

        {"title": str, "why": str, "multiple": bool, "options": [(id, label), ...]}

    ↑↓ move the option cursor, ←→ switch questions (answers are preserved),
    digits quick-pick, Space toggles a multi-select option, and the last row
    ("输入你的看法") opens an inline editor where ←→ moves the insertion
    cursor. Enter
    advances (single-select also records the highlighted option); on the last
    question Enter submits — but only once every question is answered,
    otherwise a warning points back at the first gap. The whole region erases
    on exit, so nothing but the caller's one-line summary reaches scrollback.

    Returns per-question ``(selected_ids, custom_text)`` in question order, or
    ``None`` if the user cancels. Building the structured answer/text is left
    to the caller so option id/label formatting stays in one place.
    """
    total = len(questions)
    cursors = [0] * total
    singles: list[str | None] = [None] * total
    checkeds: list[set[str]] = [set() for _ in range(total)]
    customs: list[str] = [""] * total
    st = {"q": 0, "editing": False, "warn": False, "buf": "", "buf_cursor": 0}

    # A wizard has `total` question steps plus a final submit step (index
    # `total`). ←→ moves between steps; the submit step is the rightmost item on
    # the progress row and finishes the whole wizard. Single-select advances on
    # the pick itself; multi-select adds an explicit "next" row for that.
    submit_step = total

    def custom_row(qi: int) -> int:
        return len(questions[qi]["options"])

    def next_row(qi: int) -> int | None:
        return len(questions[qi]["options"]) + 1 if questions[qi]["multiple"] else None

    def row_count(qi: int) -> int:
        return len(questions[qi]["options"]) + (2 if questions[qi]["multiple"] else 1)

    def answered(qi: int) -> bool:
        if customs[qi].strip():
            return True
        if questions[qi]["multiple"]:
            return bool(checkeds[qi])
        return singles[qi] is not None

    def first_unanswered() -> int | None:
        return next((i for i in range(total) if not answered(i)), None)

    def collect() -> list[tuple[list[str], str]]:
        result: list[tuple[list[str], str]] = []
        for i, question in enumerate(questions):
            if question["multiple"]:
                ids = [oid for oid, _label in question["options"] if oid in checkeds[i]]
            else:
                ids = [singles[i]] if singles[i] is not None else []
            result.append((ids, customs[i].strip()))
        return result

    def goto(qi: int) -> None:
        st["q"] = qi % (total + 1)  # wrap across questions + the submit step
        st["warn"] = False

    def try_submit(event) -> None:
        if first_unanswered() is None:
            event.app.exit(result=collect())
            return
        st["warn"] = True
        event.app.invalidate()

    def open_editor(event) -> None:
        st["editing"] = True
        st["buf"] = customs[st["q"]]
        st["buf_cursor"] = len(st["buf"])
        event.app.invalidate()

    def _clip(text: str, width: int) -> str:
        return text if len(text) <= width else text[: width - 1] + ELLIPSIS

    def _wrap_visual_lines(text: str, *, width: int) -> list[str]:
        width = max(1, width)
        normalized = " ".join(text.split())
        lines: list[str] = []
        current: list[str] = []
        cells = 0
        for char in normalized:
            char_width = get_cwidth(char)
            if current and cells + char_width > width:
                lines.append("".join(current))
                current = []
                cells = 0
            current.append(char)
            cells += char_width
        lines.append("".join(current))
        return lines

    def _clamp_visual_lines(text: str, *, width: int, max_lines: int) -> list[str]:
        width = max(1, width)
        lines = _wrap_visual_lines(text, width=width)
        if len(lines) <= max_lines:
            return lines
        visible = lines[:max_lines]
        # 纵向省略标记：末行无论长短都缀 …（标记「下面还有行」，不是单行超宽），
        # 为它让出 1 cell。「wrap 后按视觉行钳制」与 _ClampedCommand 同族（S4），
        # 阶段 8 合一；单行截断请走 layout.truncate。wrap 已保证行宽 ≤ width，
        # 故这个回退循环至多执行一次（去掉一个 1–2 cell 字符即 ≤ width-1）。
        last = visible[-1]
        while last and get_cwidth(last) > width - 1:
            last = last[:-1]
        visible[-1] = last + ELLIPSIS
        return visible

    def _marker(active: bool, *, anchor: bool = True) -> list[tuple[str, str]]:
        fragments: list[tuple[str, str]] = []
        if active:
            # FormattedTextControl exposes this logical position to Window so
            # wrapped content scrolls far enough to keep the active row visible.
            if anchor:
                fragments.append(("[SetCursorPosition]", ""))
            fragments.append(("class:wizard.active", f"  {GLYPHS['menu_cursor']} "))
        else:
            fragments.append(("class:wizard.item", "    "))
        return fragments

    def _line_prefix(_line_number: int, wrap_count: int) -> list[tuple[str, str]]:
        # Keep soft-wrapped text inside the wizard's visual gutter instead of
        # restarting at the terminal's left edge.
        return [("class:wizard.item", "    ")] if wrap_count else []

    def _width() -> int:
        try:
            return get_app().output.get_size().columns
        except Exception:
            return 80

    def _progress_row() -> list[tuple[str, str]]:
        # Question dots on the left; the Submit step pinned to the far right.
        on_submit = st["q"] == submit_step
        frags: list[tuple[str, str]] = [("class:wizard.item", "  ")]
        plain = "  "
        for i in range(total):
            active = st["q"] == i
            dot = "●" if active else "○"
            frags.append(("class:wizard.active" if active else "class:wizard.item", dot))
            frags.append(("class:wizard.item", " "))
            plain += dot + " "
        if not on_submit:
            count = f"  {st['q'] + 1}/{total}"
            frags.append(("class:wizard.item", count))
            plain += count
        label = "提交 submit"
        pad = max(3, _width() - get_cwidth(plain) - get_cwidth(label) - 2)
        frags.append(("class:wizard.item", " " * pad))
        frags.append(("class:wizard.active" if on_submit else "class:wizard.item", label))
        frags.append(("", "\n\n"))
        return frags

    def get_fragments() -> AnyFormattedText:
        # A rule brackets the top of the live region (indented 2 cols each side),
        # with the progress row directly beneath it — no blank line between.
        dashes = "─" * max(0, _width() - 4)
        frags: list[tuple[str, str]] = [("class:rule", f"  {dashes}\n")]
        frags.extend(_progress_row())
        if st["q"] == submit_step:
            frags.append(("class:wizard.title", "  确认提交\n\n"))
            for i, question in enumerate(questions):
                done = answered(i)
                prefix = f"  {'✓' if done else '○'} {i + 1}. "
                title = _clamp_visual_lines(
                    question["title"] or "answer question",
                    width=max(1, _width() - get_cwidth(prefix) - 2),
                    max_lines=1,
                )[0]
                frags.append(
                    (
                        "class:wizard.active" if done else "class:wizard.item",
                        f"{prefix}{title}\n",
                    )
                )
            frags.append(("", "\n"))
            if st["warn"] and first_unanswered() is not None:
                gap = first_unanswered()
                frags.append(("[SetCursorPosition]", ""))
                frags.append(("class:wizard.active", f"  ⚠ 还有第 {gap + 1} 题未作答{LABEL_SEP}←→ 去补全"))
                return frags
            frags.append(("class:wizard.hint", "  " + LABEL_SEP.join(("Enter 提交", "←→ 返回修改", "Esc 取消"))))
            return frags

        qi = st["q"]
        question = questions[qi]
        options = question["options"]
        cur = cursors[qi]
        title_lines = _wrap_visual_lines(
            question["title"] or "answer question",
            width=max(1, _width() - 4),
        )
        frags.append(("class:wizard.title", "\n".join(f"  {line}" for line in title_lines)))
        if question["multiple"]:
            if get_cwidth(title_lines[-1]) + get_cwidth("  多选") <= _width() - 4:
                frags.append(("class:wizard.item", "  多选"))
            else:
                frags.append(("class:wizard.item", "\n  多选"))
        if question["why"]:
            why_lines = _clamp_visual_lines(
                question["why"],
                width=max(1, _width() - 4),
                max_lines=4,
            )
            frags.append(("class:wizard.item", "\n" + "\n".join(f"    {line}" for line in why_lines)))
        frags.append(("", "\n\n"))
        for i, (oid, label) in enumerate(options):
            active = i == cur
            if question["multiple"]:
                mark = "☑" if oid in checkeds[qi] else "☐"
            else:
                mark = "◉" if singles[qi] == oid else "○"
            frags.extend(_marker(active))
            frags.append(("class:wizard.active" if active else "class:wizard.item", f" {i + 1} {mark} {label} "))
            frags.append(("", "\n"))
        n = len(options)
        active = cur == n
        style = "class:wizard.active" if active else "class:wizard.item"
        editing_active = st["editing"] and active
        frags.extend(_marker(active, anchor=not editing_active))
        if editing_active:
            # Keep Window's scroll anchor at the actual edit cursor, not at the
            # start of a potentially multi-line custom response.
            before = st["buf"][: st["buf_cursor"]]
            after = st["buf"][st["buf_cursor"] :]
            frags.append(("class:wizard.active", f" {n + 1} 输入你的看法：{before}"))
            frags.append(("[SetCursorPosition]", ""))
            frags.append(("class:wizard.active", f"▌{after}"))
        elif customs[qi]:
            frags.append((style, f" {n + 1} 输入你的看法{LABEL_SEP}{_clip(customs[qi], 40)} "))
        else:
            frags.append((style, f" {n + 1} 输入你的看法 "))
        frags.append(("", "\n"))
        if question["multiple"]:
            # A dedicated "next" row — Enter here advances to the next step.
            next_active = cur == n + 1
            frags.extend(_marker(next_active))
            frags.append(("class:wizard.active" if next_active else "class:wizard.item", f" {n + 2} 下一题 next "))
            frags.append(("", "\n"))
        frags.append(("", "\n"))
        if st["editing"]:
            parts = ["←→ 移动", "Enter 确认输入", "Esc 放弃"]
        elif question["multiple"]:
            parts = ["↑↓ 选项", "Space/Enter 勾选", "next 下一题", "←→ 切题", "Esc 取消"]
        else:
            parts = ["↑↓ 选项", "Enter 选择并下一题", "←→ 切题", "Esc 取消"]
        frags.append(("class:wizard.hint", "  " + LABEL_SEP.join(parts)))
        return frags

    not_editing = Condition(lambda: not st["editing"])
    is_editing = Condition(lambda: st["editing"])
    kb = KeyBindings()

    @kb.add("up", filter=not_editing)
    @kb.add("k", filter=not_editing)
    def _up(event):
        qi = st["q"]
        if qi == submit_step:
            return
        cursors[qi] = (cursors[qi] - 1) % row_count(qi)
        event.app.invalidate()

    @kb.add("down", filter=not_editing)
    @kb.add("j", filter=not_editing)
    def _down(event):
        qi = st["q"]
        if qi == submit_step:
            return
        cursors[qi] = (cursors[qi] + 1) % row_count(qi)
        event.app.invalidate()

    @kb.add("left", filter=not_editing)
    @kb.add("h", filter=not_editing)
    def _prev(event):
        goto(st["q"] - 1)
        event.app.invalidate()

    @kb.add("right", filter=not_editing)
    @kb.add("l", filter=not_editing)
    def _next(event):
        goto(st["q"] + 1)
        event.app.invalidate()

    def _activate(event, qi: int) -> None:
        # Act on the current question row. Single-select picks and advances to
        # the next step; multi-select toggles, or advances via its "next" row.
        cur = cursors[qi]
        if cur == custom_row(qi):
            open_editor(event)
            return
        if questions[qi]["multiple"]:
            if cur == next_row(qi):
                goto(qi + 1)
            else:
                checkeds[qi] ^= {questions[qi]["options"][cur][0]}
        else:
            # Single-select: an explicit pick is THE answer — drop any custom
            # text so the question never returns both (ambiguous for the model).
            singles[qi] = questions[qi]["options"][cur][0]
            customs[qi] = ""
            goto(qi + 1)
        event.app.invalidate()

    @kb.add("enter", filter=not_editing)
    @kb.add(" ", filter=not_editing)
    def _confirm(event):
        if st["q"] == submit_step:
            try_submit(event)
        else:
            _activate(event, st["q"])

    for digit in range(1, 10):

        @kb.add(str(digit), filter=not_editing)
        def _pick(event, digit=digit):
            qi = st["q"]
            if qi == submit_step:
                return
            if digit <= row_count(qi):
                cursors[qi] = digit - 1
                _activate(event, qi)

    @kb.add("c-c", filter=not_editing)
    @kb.add("escape", filter=not_editing)
    def _cancel(event):
        event.app.exit(result=None)

    # ── inline free-text editor (self-managed, no Buffer) ────────────────────
    @kb.add("enter", filter=is_editing, eager=True)
    def _commit(event):
        qi = st["q"]
        customs[qi] = st["buf"].strip()
        # Single-select is mutually exclusive: a custom answer replaces any
        # previously picked option (never return both), then advances just like
        # choosing one of the predefined options.
        if customs[qi] and not questions[qi]["multiple"]:
            singles[qi] = None
            goto(qi + 1)
        st["editing"] = False
        event.app.invalidate()

    @kb.add("escape", filter=is_editing, eager=True)
    @kb.add("c-c", filter=is_editing, eager=True)
    def _discard(event):
        st["editing"] = False
        event.app.invalidate()

    @kb.add("left", filter=is_editing, eager=True)
    def _edit_left(event):
        st["buf_cursor"] = max(0, st["buf_cursor"] - 1)
        event.app.invalidate()

    @kb.add("right", filter=is_editing, eager=True)
    def _edit_right(event):
        st["buf_cursor"] = min(len(st["buf"]), st["buf_cursor"] + 1)
        event.app.invalidate()

    @kb.add("backspace", filter=is_editing, eager=True)
    def _backspace(event):
        cursor = st["buf_cursor"]
        if cursor > 0:
            st["buf"] = st["buf"][: cursor - 1] + st["buf"][cursor:]
            st["buf_cursor"] -= 1
            event.app.invalidate()

    @kb.add(Keys.Any, filter=is_editing, eager=True)
    def _type(event):
        if event.data and event.data.isprintable():
            cursor = st["buf_cursor"]
            st["buf"] = st["buf"][:cursor] + event.data + st["buf"][cursor:]
            st["buf_cursor"] += len(event.data)
            event.app.invalidate()

    control = FormattedTextControl(get_fragments, focusable=True)
    return Application(
        layout=Layout(
            Window(
                content=control,
                wrap_lines=True,
                get_line_prefix=_line_prefix,
                always_hide_cursor=True,
                style="class:menu",
            )
        ),
        key_bindings=kb,
        style=PROMPT_STYLE,
        full_screen=False,
        erase_when_done=erase_when_done,
        input=input,
        output=output,
    )

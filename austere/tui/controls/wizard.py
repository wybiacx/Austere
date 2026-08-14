"""ask_user_question 的向导控件与它的装配。

`build_question_wizard_app` 是控件本身；上面三个函数是从 `TerminalAdapter` 下沉
的装配：把工具参数规范化后的 spec 变成控件吃的展示结构、把选项渲染成一行标签、
以及非 tty 时按行输入逐题问的降级路径。装配跟控件走，是因为「一个选项长什么样」
只有这里知道——adapter 只负责拿终端（modal）与把答案交回工具。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.utils import get_cwidth

from austere.tui import messages
from austere.tui.controls.style import PROMPT_STYLE
from austere.tui.layout import ELLIPSIS, LABEL_SEP, truncate
from austere.tui.theme import GLYPHS


def option_id(option: dict[str, object]) -> str:
    return str(option.get("id") or "").strip()


def option_label(option: dict[str, object]) -> str:
    label = str(option.get("label") or "").strip()
    description = str(option.get("description") or "").strip()
    if description:
        return f"{label}{LABEL_SEP}{description}"
    return label


def answer_text(options: list[dict[str, object]], selected_ids: list[str], custom: str) -> str:
    labels = {str(option.get("id") or "").strip(): str(option.get("label") or "").strip() for option in options}
    parts = [labels.get(option_id, option_id) for option_id in selected_ids if option_id]
    if custom:
        parts.append(messages.text("controls.wizard.custom_prefix", value=custom))
    return "；".join(part for part in parts if part)


def question_wizard_view(specs: list[dict[str, object]]) -> list[dict]:
    """规范化后的 spec → 控件吃的展示结构（每题一条）。"""
    return [
        {
            "title": str(spec["question"].get("question") or "").strip(),
            "why": str(spec["question"].get("why") or "").strip(),
            "multiple": spec["multiple"],
            "options": [(option_id(option), option_label(option)) for option in spec["options"]],
        }
        for spec in specs
    ]


async def run_question_wizard_fallback(
    specs: list[dict[str, object]],
    read_prompt: Callable[[str], Awaitable[str]],
) -> list[tuple[list[str], str]] | None:
    """Non-tty path: ask each question in order via line input."""
    results: list[tuple[list[str], str]] = []
    for index, spec in enumerate(specs, start=1):
        options = spec["options"]
        multiple = spec["multiple"]
        title = str(spec["question"].get("question") or "").strip() or messages.text("controls.wizard.untitled")
        custom_index = len(options) + 1
        labels = " ".join(f"[{n}]{option_label(o)}" for n, o in enumerate(options, start=1))
        prompt = messages.text(
            "controls.wizard.fallback.prompt",
            index=index,
            total=len(specs),
            title=title,
            labels=labels,
            key=custom_index,
        )
        while True:
            try:
                raw = (await read_prompt(prompt)).strip()
            except (EOFError, KeyboardInterrupt):
                return None
            picked: list[str] = []
            wants_custom = False
            valid = bool(raw)
            for token in raw.replace(",", " ").split():
                try:
                    idx = int(token)
                except ValueError:
                    valid = False
                    break
                if idx == custom_index:
                    wants_custom = True
                elif 1 <= idx <= len(options):
                    picked.append(option_id(options[idx - 1]))
                else:
                    valid = False
                    break
            if not valid:
                continue
            if not multiple and len(picked) > 1:
                picked = picked[:1]
            custom = ""
            if wants_custom:
                try:
                    custom = (await read_prompt(f"{messages.text('controls.wizard.fallback.custom_prompt')} ")).strip()
                except (EOFError, KeyboardInterrupt):
                    custom = ""
            if not multiple and custom:
                # Single-select is mutually exclusive: a custom answer wins,
                # so a preset option is never returned alongside it.
                picked = []
            if not picked and not custom:
                continue
            results.append((picked, custom))
            break
    return results


def _hint(names: tuple[str, ...]) -> str:
    """底部键位图例：每个片段一条目录条目，`LABEL_SEP` 是排版原语不进目录。

    走 `messages.hint` 而不是 `text`——键位名住在 `keys.py`，条目里只有占位符。
    """
    return LABEL_SEP.join(messages.hint(f"controls.wizard.hint.{name}") for name in names)


def build_question_wizard_app(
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
        # 钳位而不是环绕（D7）：题目与提交步是有序的一条流水线，从第一题左键
        # 直接落到「提交」会把「回去改上一题」变成「跳到交卷」。
        st["q"] = max(0, min(total, qi))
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
        # 为它让出 1 cell。「wrap 后按视觉行钳制」与 ClampedCommand 同族（S4），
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
            # T7 已裁决：进度点用 wizard 专用字形对，● 归还 transcript 块头。
            dot = GLYPHS["wizard_step_current"] if active else GLYPHS["wizard_step"]
            frags.append(("class:wizard.active" if active else "class:wizard.item", dot))
            frags.append(("class:wizard.item", " "))
            plain += dot + " "
        if not on_submit:
            count = f"  {st['q'] + 1}/{total}"
            frags.append(("class:wizard.item", count))
            plain += count
        label = messages.text("controls.wizard.submit")
        pad = max(3, _width() - get_cwidth(plain) - get_cwidth(label) - 2)
        frags.append(("class:wizard.item", " " * pad))
        frags.append(("class:wizard.active" if on_submit else "class:wizard.item", label))
        frags.append(("", "\n\n"))
        return frags

    def get_fragments() -> AnyFormattedText:
        # A rule brackets the top of the live region (indented 2 cols each side),
        # with the progress row directly beneath it — no blank line between.
        dashes = GLYPHS["section_rule"] * max(0, _width() - 4)
        frags: list[tuple[str, str]] = [("class:rule", f"  {dashes}\n")]
        frags.extend(_progress_row())
        if st["q"] == submit_step:
            frags.append(("class:wizard.title", f"  {messages.text('controls.wizard.confirm_title')}\n\n"))
            for i, question in enumerate(questions):
                done = answered(i)
                prefix = f"  {GLYPHS['done'] if done else GLYPHS['pending']} {i + 1}. "
                title = _clamp_visual_lines(
                    question["title"] or messages.text("controls.wizard.untitled"),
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
                unanswered = messages.text("controls.wizard.unanswered", index=gap + 1)
                goto = messages.hint("controls.wizard.goto_gap")
                frags.append(("class:wizard.active", f"  {unanswered}{LABEL_SEP}{goto}"))
                return frags
            frags.append(("class:wizard.hint", "  " + _hint(("submit", "back", "cancel"))))
            return frags

        qi = st["q"]
        question = questions[qi]
        options = question["options"]
        cur = cursors[qi]
        title_lines = _wrap_visual_lines(
            question["title"] or messages.text("controls.wizard.untitled"),
            width=max(1, _width() - 4),
        )
        frags.append(("class:wizard.title", "\n".join(f"  {line}" for line in title_lines)))
        if question["multiple"]:
            multiple = f"  {messages.text('controls.wizard.multiple')}"
            if get_cwidth(title_lines[-1]) + get_cwidth(multiple) <= _width() - 4:
                frags.append(("class:wizard.item", multiple))
            else:
                frags.append(("class:wizard.item", f"\n{multiple}"))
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
            editing_label = messages.text("controls.wizard.custom_row.editing")
            frags.append(("class:wizard.active", f" {n + 1} {editing_label}{before}"))
            frags.append(("[SetCursorPosition]", ""))
            frags.append(("class:wizard.active", f"▌{after}"))
        elif customs[qi]:
            custom_label = messages.text("controls.wizard.custom_row")
            frags.append((style, f" {n + 1} {custom_label}{LABEL_SEP}{truncate(customs[qi], 40)} "))
        else:
            frags.append((style, f" {n + 1} {messages.text('controls.wizard.custom_row')} "))
        frags.append(("", "\n"))
        if question["multiple"]:
            # A dedicated "next" row — Enter here advances to the next step.
            next_active = cur == n + 1
            frags.extend(_marker(next_active))
            next_label = messages.text("controls.wizard.next_row")
            frags.append(("class:wizard.active" if next_active else "class:wizard.item", f" {n + 2} {next_label} "))
            frags.append(("", "\n"))
        frags.append(("", "\n"))
        if st["editing"]:
            hint = _hint(("move", "confirm_input", "discard"))
        elif question["multiple"]:
            hint = _hint(("options", "toggle", "next", "switch", "cancel"))
        else:
            hint = _hint(("options", "pick_next", "switch", "cancel"))
        frags.append(("class:wizard.hint", "  " + hint))
        return frags

    not_editing = Condition(lambda: not st["editing"])
    is_editing = Condition(lambda: st["editing"])
    kb = KeyBindings()

    # 共享导航约定（阶段 10，I1/D7）：hjkl 与方向键等价，越界一律钳位。
    @kb.add("up", filter=not_editing)
    @kb.add("k", filter=not_editing)
    def _up(event):
        qi = st["q"]
        if qi == submit_step:
            return
        cursors[qi] = max(0, cursors[qi] - 1)
        event.app.invalidate()

    @kb.add("down", filter=not_editing)
    @kb.add("j", filter=not_editing)
    def _down(event):
        qi = st["q"]
        if qi == submit_step:
            return
        cursors[qi] = min(row_count(qi) - 1, cursors[qi] + 1)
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
    def _confirm(event):
        if st["q"] == submit_step:
            try_submit(event)
        else:
            _activate(event, st["q"])

    @kb.add(" ", filter=not_editing)
    def _toggle(event):
        # 共享 Space 约定（阶段 10，I1）：只在多选题的选项行切换勾选。单选题、
        # 自定义输入行、「下一题」行与提交步都不给它动作——空格是滚屏的肌肉
        # 记忆键，在那些位置上等同 Enter 会把一次误触变成一次提交。
        qi = st["q"]
        if qi == submit_step or not questions[qi]["multiple"]:
            return
        cur = cursors[qi]
        if cur >= len(questions[qi]["options"]):
            return
        checkeds[qi] ^= {questions[qi]["options"][cur][0]}
        event.app.invalidate()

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

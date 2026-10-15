"""ask_user_question 的向导控件与它的装配。

`build_question_wizard_app` 是控件本身；上面三个函数是从 `TerminalAdapter` 下沉
的装配：把工具参数规范化后的 spec 变成控件吃的展示结构、把选项渲染成一行标签、
以及非 tty 时按行输入逐题问的降级路径。装配跟控件走，是因为「一个选项长什么样」
只有这里知道——adapter 只负责拿终端（modal）与把答案交回工具。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.containers import ConditionalContainer, HSplit, Window
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.utils import get_cwidth

from austere.tui import messages
from austere.tui.clipboard import empty_clipboard_hint, read_clipboard
from austere.tui.controls.frame import FRAME_INSET, frame_mode
from austere.tui.controls.frame import framed as framed_container
from austere.tui.controls.inline_editor import InlineEditor
from austere.tui.controls.modal import ModalPanel
from austere.tui.controls.transcript import ScrollableChoiceControl, ScrollableTextControl
from austere.tui.layout import ELLIPSIS, LABEL_SEP, truncate
from austere.tui.theme import GLYPHS

#: 自定义答案行占住 mark 那一列的空位。它**不该**拿一个真 mark：`answered()` 与
#: `collect()` 都把自定义文本与选项**并列**而非互斥，给它 `◉`/`☑` 会读成同一个
#: 选项组的成员。但那一列得空出来，否则自定义行的文本比上面每个选项行左移一格。
#: 宽度从字形本身算而不是硬写一个空格——换字形时不会静默错位。
_CUSTOM_ROW_MARK_GAP = " " * get_cwidth(GLYPHS["pending"])

#: 每一行的光标槽：选中行放 `›`，其余行留同宽空白。宽度是行内容的左偏移，
#: 也是「没有登记文本列的行」的续行缩进兜底值。
_ROW_MARKER = f"  {GLYPHS['menu_cursor']} "
_ROW_MARKER_WIDTH = get_cwidth(_ROW_MARKER)
_ROW_MARKER_BLANK = " " * _ROW_MARKER_WIDTH


def option_id(option: dict[str, object]) -> str:
    return str(option.get("id") or "").strip()


def option_label(option: dict[str, object]) -> str:
    label = str(option.get("label") or "").strip()
    description = str(option.get("description") or "").strip()
    if description:
        return f"{label}{LABEL_SEP}{description}"
    return label


#: 答案文本的**模型侧**写法（D24）不在这里，住 core 那一侧的
#: `user_question/answers.py`（`build_question_answer` / `build_answer_text`）。
#: 它拼出的串进工具结果喂模型并被持久化，翻译它会让工具结果与审计记录随 UI
#: locale 变——判据同 D13 对工具显示名的那条。落在 core 而不是渲染层，是因为
#: 终端之外的任何前端都要拼同一个形状，一份实现才谈得上「契约」。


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
            # 全角逗号一并认：中文输入法下 `1，3` 与 `1,3` 是同一次输入，只认
            # 半角会让整行落进 `valid = False` 并静默重问一遍。
            for token in raw.replace("，", " ").replace(",", " ").split():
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


# A frame legend is one row, and it sheds items from the second-to-last
# backwards. These are the conveniences a user can do without (reading long
# options, caret motion, paste); ordered just before the closing item, they go
# first and the actions that answer the question stay.
_FRAME_LEGEND_SHED_FIRST = ("paste", "move", "read_options")


def _frame_order(names: tuple[str, ...]) -> tuple[str, ...]:
    *body, last = names
    keep = [name for name in body if name not in _FRAME_LEGEND_SHED_FIRST]
    shed = [name for name in _FRAME_LEGEND_SHED_FIRST if name in body]
    return (*keep, *shed, last)


def _strip_trailing_newlines(frags: list[tuple[str, str]]) -> None:
    """Drop the blank rows a body ends with, in place: inside a frame the
    border closes the body, and a trailing newline would leave an empty row
    above it."""
    while frags and frags[-1][1].endswith("\n"):
        style, text = frags[-1]
        text = text.rstrip("\n")
        if text:
            frags[-1] = (style, text)
            return
        frags.pop()


def _hint(names: tuple[str, ...]) -> str:
    """底部键位图例：每个片段一条目录条目，`LABEL_SEP` 是排版原语不进目录。

    走 `messages.hint` 而不是 `text`——键位名住在 `keys.py`，条目里只有占位符。
    """
    return LABEL_SEP.join(messages.hint(f"controls.wizard.hint.{name}") for name in names)


def build_question_wizard_panel(
    questions: list[dict], *, separate_header: bool = True, framed: bool = False
) -> ModalPanel:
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

    The embedded header scrolls independently with PageUp/PageDown or the mouse
    wheel; the standalone harness keeps the inline header via separate_header=False.
    Returns per-question ``(selected_ids, custom_text)`` in question order, or
    ``None`` if the user cancels. Building the structured answer/text is left
    to the caller so option id/label formatting stays in one place.
    """
    total = len(questions)
    cursors = [0] * total
    singles: list[str | None] = [None] * total
    checkeds: list[set[str]] = [set() for _ in range(total)]
    customs: list[str] = [""] * total
    editor = InlineEditor()
    # 逻辑行号 → 该行软换行后的续行缩进（cells）。每次 get_fragments() 重建，
    # 因为行号随当前题的选项数与折行情况变。
    wrap_indents: dict[int, int] = {}
    # `session` 是编辑会话的世代号，提交或放弃时 +1。在途的剪贴板读取拿它对表
    # ——同主输入框的 `_buffer_epoch`（见 controls/input_app）。
    st = {"q": 0, "editing": False, "warn": False, "notice": "", "session": 0}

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
        control.follow_cursor()
        next_question = max(0, min(total, qi))
        if next_question != st["q"]:
            preview.offset = 0
        st["q"] = next_question
        st["warn"] = False

    def try_submit(event) -> None:
        if first_unanswered() is None:
            panel.complete(event, collect())
            return
        st["warn"] = True
        event.app.invalidate()

    def open_editor(event) -> None:
        st["editing"] = True
        st["notice"] = ""
        editor.reset(customs[st["q"]])
        event.app.invalidate()

    def close_editor() -> None:
        # 只在关闭这一端递增：开编辑器必然跟在一次关闭之后（`open_editor` 只在
        # 非编辑态可达），两端都加只是同一件事记两遍，没有哪个用例能把它们分开。
        st["editing"] = False
        st["notice"] = ""
        st["session"] += 1

    def edit(event, action) -> None:
        """一次编辑动作：清掉上一次的提示，跑动作，重画。

        提示与 `st["warn"]` 同生命周期——它是对**刚才那一次**按键的回应，下一次
        按键就该让位，否则一条「换行已折叠」会一直挂到编辑结束。
        """
        st["notice"] = ""
        action()
        event.app.invalidate()

    def _paste_text(data: str) -> None:
        # 丢弃优先于折叠：两者都发生时该说的是那件有损的。
        result = editor.insert_paste(data)
        if result.stripped:
            st["notice"] = messages.text("controls.wizard.paste.stripped")
        elif result.collapsed:
            st["notice"] = messages.text("controls.wizard.paste.flattened")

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
        # 为它让出 1 cell。「wrap 后按视觉行钳制」与 ClampedCommand 同族；
        # 单行截断请走 layout.truncate。wrap 已保证行宽 ≤ width，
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
            fragments.append(("class:wizard.active", _ROW_MARKER))
        else:
            fragments.append(("class:wizard.item", _ROW_MARKER_BLANK))
        return fragments

    def _row_text_column(row_prefix: str) -> int:
        """一行的文本从第几列开始：光标槽 + 编号/字形前缀。"""
        return _ROW_MARKER_WIDTH + get_cwidth(row_prefix)

    def _hang(text: str, column: int) -> str:
        """把一行文本预折成挂在 `column` 列下的多行（D32）。

        不交给 Window 的软换行，理由是精度：prompt_toolkit 的
        `UIContent.get_height_for_line` 用整除估算行高（`text_width -= width`），
        而真实渲染逐字符换行——一个 2 格宽的 CJK 字跨不过边界，每行要浪费 1 格。
        缩进越深剩余宽度越窄，误差累积得越快：36 列 / 缩进 9 的中文选项估 5 行、
        实渲 6 行，滚动便按错的高度算，↓ 到自定义行时光标会整个滚出视野。
        标题与 why 一直是自己预折的（`_wrap_visual_lines`），选项此前是唯一
        依赖软换行的行——把它并过来，每个逻辑行就恰好是一个视觉行，估算与渲染
        再无分歧。留一格给行尾那个空格，免得它自己折成一行。
        """
        lines = _wrap_visual_lines(text, width=max(1, _width() - column - 1))
        return f"\n{' ' * column}".join(lines)

    def _note_wrap_indent(frags: list[tuple[str, str]], indent: int) -> None:
        """给「接下来那一行」登记它的续行缩进，键是逻辑行号。

        行号从已累积片段里的换行数现算，而不是另记一个计数器：计数器要在每个
        append 点维护，漏一处就整屏错位，而这里最多几十个片段，重算不值一提。
        """
        wrap_indents[sum(text.count("\n") for _style, text in frags)] = indent

    def _line_prefix(line_number: int, wrap_count: int) -> list[tuple[str, str]]:
        # 续行不能回到 gutter：选项标签常常两三行，一个固定 4 空格的缩进会让折
        # 下来的文字跑到编号与 mark 的下方，读起来像新的一条而不是同一条的延续。
        # 登记过文本列的行（选项、自定义行、next 行）挂在自己首字符下方，其余行
        # （标题、why、图例——它们都在拼接时就按 gutter 预折过）沿用 gutter。
        if not wrap_count:
            return []
        return [("class:wizard.item", " " * wrap_indents.get(line_number, _ROW_MARKER_WIDTH))]

    def _width() -> int:
        # Inside a frame the text has the columns between the borders: D32's
        # prefolding must fold at the width the rows actually get.
        try:
            columns = get_app().output.get_size().columns
        except Exception:
            return 80
        return columns - FRAME_INSET if framed and frame_mode() == "box" else columns

    def _progress_row() -> list[tuple[str, str]]:
        # Question dots on the left; the Submit step pinned to the far right.
        on_submit = st["q"] == submit_step
        frags: list[tuple[str, str]] = [("class:wizard.item", "  ")]
        plain = "  "
        for i in range(total):
            active = st["q"] == i
            # 进度点用 wizard 专用字形对，● 归还 transcript 块头。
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

    def get_header() -> AnyFormattedText:
        # The full-width rule belongs to the interaction boundary, not the text
        # gutter; inside a frame the frame's top border is that boundary.
        frags: list[tuple[str, str]] = []
        if not framed:
            frags.append(("class:rule", f"{GLYPHS['section_rule'] * max(0, _width())}\n"))
        frags.extend(_progress_row())
        if st["q"] == submit_step:
            return frags
        question = questions[st["q"]]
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
            why_lines = _clamp_visual_lines(question["why"], width=max(1, _width() - 4), max_lines=4)
            frags.append(("class:wizard.item", "\n" + "\n".join(f"    {line}" for line in why_lines)))
        frags.append(("", "\n" if separate_header else "\n\n"))
        return frags

    def get_fragments() -> AnyFormattedText:
        wrap_indents.clear()
        frags = list(get_header()) if not separate_header or st["q"] == submit_step else []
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
                unanswered = messages.text(
                    "controls.wizard.unanswered",
                    warning=GLYPHS["warning"],
                    index=gap + 1,
                )
                goto = messages.hint("controls.wizard.goto_gap")
                frags.append(("class:wizard.active", f"  {unanswered}{LABEL_SEP}{goto}"))
                return frags
            if framed:
                _strip_trailing_newlines(frags)
            else:
                frags.append(("class:wizard.hint", "  " + _hint(legend_names())))
            return frags

        qi = st["q"]
        question = questions[qi]
        options = question["options"]
        cur = cursors[qi]
        for i, (oid, label) in enumerate(options):
            active = i == cur
            if question["multiple"]:
                mark = GLYPHS["checkbox_on"] if oid in checkeds[qi] else GLYPHS["checkbox_off"]
            else:
                # 空心单选复用 `pending`：「还没选」与「还没开始」是同一族语义，
                # 另起一个同字符的 token 名反而与不变量 8「一符一义」相左。
                mark = GLYPHS["radio_on"] if singles[qi] == oid else GLYPHS["pending"]
            row_prefix = f" {i + 1} {mark} "
            frags.extend(_marker(active))
            frags.append(
                (
                    "class:wizard.active" if active else "class:wizard.item",
                    f"{row_prefix}{_hang(label, _row_text_column(row_prefix))} ",
                )
            )
            frags.append(("", "\n"))
        n = len(options)
        active = cur == n
        style = "class:wizard.active" if active else "class:wizard.item"
        editing_active = st["editing"] and active
        # 三个分支共用同一个前缀，续行缩进也只登记一次——写三份的话，改 mark 槽
        # 的人只会记得改看得见的那两份。
        custom_prefix = f" {n + 1} {_CUSTOM_ROW_MARK_GAP} "
        _note_wrap_indent(frags, _row_text_column(custom_prefix))
        frags.extend(_marker(active, anchor=not editing_active))
        if editing_active:
            # Keep Window's scroll anchor at the actual edit cursor, not at the
            # start of a potentially multi-line custom response.
            before = editor.text[: editor.cursor]
            after = editor.text[editor.cursor :]
            editing_label = messages.text("controls.wizard.custom_row.editing")
            frags.append(("class:wizard.active", f"{custom_prefix}{editing_label}{before}"))
            frags.append(("[SetCursorPosition]", ""))
            frags.append(("class:wizard.active", f"{GLYPHS['caret']}{after}"))
        elif customs[qi]:
            custom_label = messages.text("controls.wizard.custom_row")
            frags.append((style, f"{custom_prefix}{custom_label}{LABEL_SEP}{truncate(customs[qi], 40)} "))
        else:
            custom_label = messages.text("controls.wizard.custom_row")
            frags.append((style, f"{custom_prefix}{custom_label} "))
        frags.append(("", "\n"))
        if question["multiple"]:
            # A dedicated "next" row — Enter here advances to the next step.
            next_active = cur == n + 1
            next_prefix = f" {n + 2} "
            _note_wrap_indent(frags, _row_text_column(next_prefix))
            frags.extend(_marker(next_active))
            next_label = messages.text("controls.wizard.next_row")
            frags.append(("class:wizard.active" if next_active else "class:wizard.item", f"{next_prefix}{next_label} "))
            frags.append(("", "\n"))
        frags.append(("", "\n"))
        if st["notice"]:
            # 提示顶替图例（同 submit 步的未答警告），不另占一行——图例行本来
            # 就在跟宽度抢地方，多一行会把选项挤出窄终端。存的是成句结果而不是
            # key：写入点各自 `messages.text("字面量")`，目录守卫因此看得见它们。
            frags.append(("class:wizard.active", "  " + str(st["notice"])))
            return frags
        if framed:
            # The legend lives on the frame: no blank row waiting for it.
            _strip_trailing_newlines(frags)
        else:
            frags.append(("class:wizard.hint", "  " + _hint(legend_names())))
        return frags

    def legend_names() -> tuple[str, ...]:
        """The legend for the current step, in-menu row and frame alike."""
        if st["q"] == submit_step:
            return ("submit", "back", "cancel")
        if st["editing"]:
            # 只广告粘贴一条。Home/End、词移动、词删除、行删除是通用编辑器约定，
            # 图例行本来就在跟宽度抢地方；粘贴不同——它是本仓自己绑的键（Alt+V 在
            # Windows Terminal 下是 Ctrl+V 的替身），横幅上也是这么广告的。
            return ("move", "confirm_input", "paste", "discard")
        if questions[st["q"]]["multiple"]:
            return ("read_options", "options", "toggle", "next", "switch", "cancel")
        return ("read_options", "options", "pick_next", "switch", "cancel")

    not_editing = Condition(lambda: not st["editing"])
    is_editing = Condition(lambda: st["editing"])
    kb = KeyBindings()

    @kb.add("c-pageup", filter=not_editing)
    @kb.add("c-pagedown", filter=not_editing)
    def _read_options(event):
        control.scroll(-1 if event.key_sequence[-1].key == Keys.ControlPageUp else 1, page=True)

    # 共享导航约定（D7）：hjkl 与方向键等价，越界一律钳位。
    @kb.add("up", filter=not_editing)
    @kb.add("k", filter=not_editing)
    def _up(event):
        qi = st["q"]
        if qi == submit_step:
            return
        control.follow_cursor()
        cursors[qi] = max(0, cursors[qi] - 1)
        event.app.invalidate()

    @kb.add("down", filter=not_editing)
    @kb.add("j", filter=not_editing)
    def _down(event):
        qi = st["q"]
        if qi == submit_step:
            return
        control.follow_cursor()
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
        control.follow_cursor()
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
        # 共享 Space 约定：只在多选题的选项行切换勾选。单选题、
        # 自定义输入行、「下一题」行与提交步都不给它动作——空格是滚屏的肌肉
        # 记忆键，在那些位置上等同 Enter 会把一次误触变成一次提交。
        qi = st["q"]
        if qi == submit_step or not questions[qi]["multiple"]:
            return
        cur = cursors[qi]
        if cur >= len(questions[qi]["options"]):
            return
        control.follow_cursor()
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
        panel.complete(event, None)

    # ── inline free-text editor（D26） ────────────────────────────────────────
    # 文本模型是 `InlineEditor`，光标该跳到哪一律问 `Document`——向导整体是一个
    # `FormattedTextControl`，`buffer_has_focus` 恒为 False，prompt_toolkit 的默认
    # 编辑表在这里一条都不生效，所以每条都要自己绑；但词边界不自己算（不变量 3）。
    #
    # eager 的边界：`escape` 与 `Keys.Any` **不能** eager。一旦有了 `escape b`
    # 这类双键序列，eager 会让处理器在第一个键就独占裁决（`eager_matches` 的筛选
    # 是无条件的），Alt 组合永远到不了。去掉之后靠库自己的排序活着——精确绑定排在
    # `Any` 之后、处理器取最后一个匹配，所以单独的 Esc 仍然胜过 `Any`；孤立的 Esc
    # 由下面 Application 上的两个超时按时 flush 成「放弃」。
    @kb.add("enter", filter=is_editing, eager=True)
    def _commit(event):
        qi = st["q"]
        customs[qi] = editor.text.strip()
        # Single-select is mutually exclusive: a custom answer replaces any
        # previously picked option (never return both), then advances just like
        # choosing one of the predefined options.
        if customs[qi] and not questions[qi]["multiple"]:
            singles[qi] = None
            goto(qi + 1)
        close_editor()
        event.app.invalidate()

    @kb.add("escape", filter=is_editing)
    @kb.add("c-c", filter=is_editing, eager=True)
    def _discard(event):
        close_editor()
        event.app.invalidate()

    @kb.add("left", filter=is_editing, eager=True)
    def _edit_left(event):
        edit(event, lambda: editor.move_char(-1))

    @kb.add("right", filter=is_editing, eager=True)
    def _edit_right(event):
        edit(event, lambda: editor.move_char(1))

    @kb.add("home", filter=is_editing, eager=True)
    @kb.add("c-a", filter=is_editing, eager=True)
    def _edit_line_start(event):
        edit(event, editor.move_line_start)

    @kb.add("end", filter=is_editing, eager=True)
    @kb.add("c-e", filter=is_editing, eager=True)
    def _edit_line_end(event):
        edit(event, editor.move_line_end)

    @kb.add("escape", "b", filter=is_editing)
    @kb.add("c-left", filter=is_editing, eager=True)
    def _edit_word_left(event):
        edit(event, editor.move_word_left)

    @kb.add("escape", "f", filter=is_editing)
    @kb.add("c-right", filter=is_editing, eager=True)
    def _edit_word_right(event):
        edit(event, editor.move_word_right)

    @kb.add("backspace", filter=is_editing, eager=True)
    def _backspace(event):
        edit(event, editor.delete_before_cursor)

    @kb.add("delete", filter=is_editing, eager=True)
    def _delete(event):
        edit(event, editor.delete_after_cursor)

    @kb.add("escape", "backspace", filter=is_editing)
    def _delete_word_before(event):
        edit(event, editor.delete_word_before)

    @kb.add("c-w", filter=is_editing, eager=True)
    def _delete_big_word_before(event):
        # Ctrl+W 按空白分词、Alt+Backspace 按字母数字分词——沿用 readline 的
        # unix-word-rubout / backward-kill-word 之分，与主输入框一致。
        edit(event, lambda: editor.delete_word_before(whitespace_only=True))

    @kb.add("escape", "d", filter=is_editing)
    def _delete_word_after(event):
        edit(event, editor.delete_word_after)

    @kb.add("c-k", filter=is_editing, eager=True)
    def _kill_to_end(event):
        edit(event, editor.kill_to_line_end)

    @kb.add("c-u", filter=is_editing, eager=True)
    def _kill_to_start(event):
        edit(event, editor.kill_to_line_start)

    @kb.add(Keys.BracketedPaste, filter=is_editing, eager=True)
    def _bracketed_paste(event):
        # 终端 ⌘V。以前没有这条绑定，粘贴被 eager 的 `Keys.Any` 抢走后交给
        # `event.data.isprintable()` 整段求值——一个换行就废掉整次粘贴，且没有
        # 任何反馈。
        edit(event, lambda: _paste_text(event.data))

    @kb.add("c-v", filter=is_editing, eager=True)
    @kb.add("escape", "v", filter=is_editing)
    def _clipboard_paste(event):
        # 系统剪贴板要 shell 出去读，放线程里，绝不阻塞事件循环（同主输入框）。
        # 附件那一套不带进来：这里是一个自由文本答案，不是带附件的草稿。
        #
        # 绑定本身是**同步**的，只有读取部分进后台任务：世代号必须在按键这一步
        # 就取到手。写成 async 绑定的话协程体要等到下一个事件循环 tick 才开始跑，
        # 那时用户可能已经按过 Enter——取到的就是新世代，守卫当场失效。
        st["notice"] = ""
        session = st["session"]

        async def read_and_insert() -> None:
            content = await asyncio.to_thread(read_clipboard)
            if session != st["session"]:
                # 读取期间这次编辑会话已经结束（子进程有 5 秒超时，WSL 还要先起
                # powershell，等待窗口是秒级的——用户在没有反馈时按 Enter 完全
                # 现实）。内容属于上一次会话，插进去会写进另一道题的答案；提示
                # 同样不能留，它是对上一次按键的回应，挂在新一题的图例位置只会
                # 更误导。整个丢弃。
                return
            if content.kind == "text" and content.text:
                _paste_text(content.text)
            elif content.kind == "empty":
                st["notice"] = empty_clipboard_hint()
            else:
                st["notice"] = messages.text("controls.wizard.paste.not_text")
            event.app.invalidate()

        event.app.create_background_task(read_and_insert())

    @kb.add(Keys.Any, filter=is_editing)
    def _type(event):
        if event.data and event.data.isprintable():
            edit(event, lambda: editor.insert(event.data))

    preview = ScrollableTextControl(get_header)
    control = ScrollableChoiceControl(
        get_fragments, allow_reading=not_editing & Condition(lambda: st["q"] != submit_step)
    )
    window = Window(
        content=control,
        wrap_lines=True,
        get_line_prefix=_line_prefix,
        always_hide_cursor=True,
        style="class:menu",
        height=Dimension(min=1),
        dont_extend_height=separate_header,
    )
    container = window
    if separate_header:
        reviewing = Condition(lambda: st["q"] != submit_step)
        container = HSplit([ConditionalContainer(Window(preview), reviewing), window])

        @kb.add("pageup", filter=reviewing)
        def _preview_up(event):
            preview.scroll(-max(1, preview.height - 1))
            event.app.invalidate()

        @kb.add("pagedown", filter=reviewing)
        def _preview_down(event):
            preview.scroll(max(1, preview.height - 1))
            event.app.invalidate()

    if framed:

        def frame_legend():
            return [messages.hint_item(f"controls.wizard.hint.{name}") for name in _frame_order(legend_names())]

        container = framed_container(container, title=messages.text("controls.wizard.frame_title"), legend=frame_legend)
    panel = ModalPanel(container, control, kb, on_close=close_editor)
    return panel


def build_question_wizard_app(
    questions: list[dict],
    *,
    erase_when_done: bool = True,
    input=None,
    output=None,
) -> Application[list[tuple[list[str], str]] | None]:
    return build_question_wizard_panel(questions, separate_header=False).standalone(
        input=input,
        output=output,
        erase_when_done=erase_when_done,
    )

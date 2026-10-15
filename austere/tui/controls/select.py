"""箭头选择菜单。

审批、`/resume` 选单、rollback 范围三处共用；`header` 是与菜单同生共死的瞬态
上下文（审批面板经 `ANSI(...)` 传进来）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from prompt_toolkit.application.current import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import AnyFormattedText, StyleAndTextTuples, to_formatted_text
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout.containers import HSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.utils import get_cwidth

from austere.tui import messages
from austere.tui.controls.frame import LegendItem, TitleFit
from austere.tui.controls.frame import framed as framed_container
from austere.tui.controls.modal import ModalPanel, ModalPresentation, docked_modal_height
from austere.tui.controls.transcript import ScrollableTextControl
from austere.tui.keys import KEY_ALTERNATIVE_SEP, digit_range, key
from austere.tui.layout import LABEL_SEP
from austere.tui.theme import GLYPHS


@dataclass(frozen=True)
class ChoiceLabel:
    """A numbered action with a quiet description; plain strings keep the generic menu style."""

    text: str
    hint: str = ""

    def __str__(self) -> str:
        return f"{self.text}{LABEL_SEP}{self.hint}" if self.hint else self.text


def build_select_panel(
    title: str,
    choices: list[tuple[str, str | ChoiceLabel]],
    default_index: int = 0,
    *,
    cancel_hint: str | None = None,
    show_hint: bool = True,
    leading_blank: bool = False,
    header: AnyFormattedText | None = None,
    page_size: int | None = None,
    separate_header: bool = True,
    presentation: ModalPresentation = "docked",
    framed: bool = False,
    frame_title: str | StyleAndTextTuples | None = None,
    frame_title_fit: TitleFit = "lead",
    danger: bool = False,
) -> ModalPanel:
    """Build an arrow-key select menu.

    `header` is transient context rendered above the menu inside the same
    dynamic region (e.g. an approval panel), erased together with the menu on
    exit. Pass prompt_toolkit formatted text — Rich content goes through
    `ANSI(...)` first.

    `framed` wraps the panel in the docked-panel frame (D47): the title moves
    to the top border (`frame_title`, defaulting to `title`; styled fragments
    are accepted, and `frame_title_fit` picks how an over-wide one gives way),
    the key legend to
    the bottom border, and `danger` colors the border for a risky approval. A
    full-screen panel keeps only the title rule. Unframed menus (standalone
    apps) keep their title and hint rows inside the menu.
    """
    action_menu = any(isinstance(label, ChoiceLabel) for _, label in choices)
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

    def _visible_choices() -> list[tuple[int, tuple[str, str | ChoiceLabel]]]:
        start, end = _visible_range()
        return list(enumerate(choices[start:end], start=start))

    menu_title = "" if framed else title

    def hint_keys() -> tuple[str, tuple[int, int] | None, str]:
        """(confirm keys, (page, pages) or None, cancel wording): one source for
        the in-menu hint row and the frame legend."""
        digit_count = min(len(_visible_choices()), 9)
        enter = key("enter")
        # 数字范围的写法与「任选其一」的连接符都取自 `keys.py`：这一行与
        # /help 键位节写的是同一套排版，不能各拼各的。
        confirm_keys = f"{digit_range(digit_count)}{KEY_ALTERNATIVE_SEP}{enter}" if digit_count > 1 else enter
        page = (_page_index() + 1, _page_count()) if effective_page_size is not None else None
        return confirm_keys, page, cancel_hint or messages.text("controls.select.cancel")

    def legend() -> list[LegendItem]:
        if not show_hint:
            return []
        confirm_keys, page, cancel = hint_keys()
        items: list[LegendItem] = [messages.hint_item("controls.select.hint.confirm", keys=confirm_keys)]
        if page is not None:
            items.append(messages.hint_item("controls.select.hint.page", current=page[0], total=page[1]))
        items.append(messages.hint_item("controls.select.hint.cancel", hint=cancel))
        return items

    def get_fragments() -> AnyFormattedText:
        fragments: list[tuple[str, str]] = []
        if leading_blank:
            fragments.append(("", "\n"))
        if header is not None and not separate_header:
            fragments.append(("", "\n"))
            fragments.extend(to_formatted_text(header))
            fragments.append(("", "\n\n"))
        if menu_title:
            # An empty title packs the options right under the header — the
            # header already tells the user a decision is being asked for.
            fragments.extend(
                [
                    ("class:menu.title", f"  {menu_title}\n"),
                    ("", "\n"),
                ]
            )
        visible_choices = _visible_choices()
        label_width = (
            max(
                (
                    get_cwidth(label.text if isinstance(label, ChoiceLabel) else label)
                    for _, (_, label) in visible_choices
                ),
                default=0,
            )
            if action_menu
            else 0
        )
        for ordinal, (i, (_value, label)) in enumerate(visible_choices, start=1):
            if i == selected:
                fragments.append(("class:menu.marker", f"  {GLYPHS['menu_cursor']} "))
            else:
                fragments.append(("class:muted", "    "))
            style = "class:menu.selected" if i == selected else "class:menu.item"
            if action_menu:
                text = label.text if isinstance(label, ChoiceLabel) else label
                number = f"{ordinal}. " if ordinal <= 9 else "   "
                fragments.append((style, f"{number}{text}"))
                if isinstance(label, ChoiceLabel) and label.hint:
                    padding = " " * (label_width - get_cwidth(text))
                    fragments.append(("class:menu.description", f"{padding}{LABEL_SEP}{label.hint}"))
            else:
                fragments.append((style, f" {label} "))
            fragments.append(("", "\n"))
        if show_hint and not framed:
            fragments.append(("", "\n"))
            confirm_keys, page, cancel = hint_keys()
            parts = [messages.hint("controls.select.hint.confirm", keys=confirm_keys)]
            if page is not None:
                parts.append(messages.hint("controls.select.hint.page", current=page[0], total=page[1]))
            parts.append(messages.hint("controls.select.hint.cancel", hint=cancel))
            fragments.append(("class:menu.hint", "  " + LABEL_SEP.join(parts)))
        elif framed and fragments and fragments[-1] == ("", "\n"):
            # The legend lives on the frame: no trailing blank row in the menu.
            fragments.pop()
        return fragments

    control = FormattedTextControl(
        get_fragments,
        focusable=True,
        get_cursor_position=lambda: Point(x=0, y=selected - _visible_range()[0] + (2 if menu_title else 0)),
    )

    # 共享导航约定（D7）：hjkl 与方向键等价，越界一律钳位。
    # 钳位而不是环绕，是因为这个菜单的首尾常常是「批准」与「取消」——一次
    # 越界的 ↑ 环绕过去就是最危险的相邻。
    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal selected
        start, _end = _visible_range()
        selected = max(start, selected - 1)
        event.app.invalidate()

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal selected
        _start, end = _visible_range()
        selected = min(end - 1, selected + 1)
        event.app.invalidate()

    @kb.add("left")
    @kb.add("h")
    def _previous_page(event):
        nonlocal selected
        if effective_page_size is None or _page_index() == 0:
            return
        offset = selected % effective_page_size
        selected = max(0, (_page_index() - 1) * effective_page_size + offset)
        event.app.invalidate()

    @kb.add("right")
    @kb.add("l")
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
        panel.complete(event, choices[selected][0])

    @kb.add("c-c")
    @kb.add("escape")
    def _cancel(event):
        panel.complete(event, None)

    # Digit keys pick the numbered option directly (one keystroke to confirm).
    for digit_index in range(max_digit_count):

        @kb.add(str(digit_index + 1))
        def _pick(event, index=digit_index):
            visible = _visible_choices()
            if index >= len(visible):
                return
            panel.complete(event, visible[index][1][0])

    def menu_height() -> Dimension:
        # Favor actions over the preview when the frame consumes rows, so it
        # does not crowd out the cancel row. Framed, the legend is no longer
        # part of the menu's own height, so a long preview could otherwise
        # take the rows of the last actions: every visible action keeps a row
        # while the terminal can spare one beside the frame's own two.
        if not framed:
            return Dimension(min=1, weight=1)
        rows = get_app().output.get_size().rows
        # The modal's own ceiling, less the frame's top and bottom rows; past
        # that the menu scrolls with its cursor rather than overflow the panel.
        ceiling = docked_modal_height(rows) if presentation == "docked" else rows
        return Dimension(min=max(1, min(len(_visible_choices()), ceiling - 2)), weight=2)

    menu = Window(
        content=control,
        always_hide_cursor=True,
        style="class:menu",
        dont_extend_height=True,
        height=menu_height,
    )
    sections = []
    if separate_header and header is not None:
        preview = ScrollableTextControl(header)
        sections.append(Window(preview, height=None))
        if action_menu:
            sections.append(Window(height=Dimension(min=0, preferred=1, max=1)))

        @kb.add("pageup")
        def _preview_up(event):
            preview.scroll(-max(1, preview.height - 1))
            event.app.invalidate()

        @kb.add("pagedown")
        def _preview_down(event):
            preview.scroll(max(1, preview.height - 1))
            event.app.invalidate()

    container = HSplit([*sections, menu]) if sections else menu
    if framed:
        container = framed_container(
            container,
            title=frame_title if frame_title is not None else title,
            legend=legend,
            border_style="class:frame.border.danger" if danger else "class:frame.border",
            mode="title" if presentation == "fullscreen" else "box",
            title_fit=frame_title_fit,
        )
    panel = ModalPanel(container, control, kb, presentation=presentation)
    return panel


async def run_select_fallback(
    title: str,
    choices: list[tuple[str, str | ChoiceLabel]],
    read_prompt: Callable[[str], Awaitable[str]],
) -> str | None:
    labels = " ".join(f"[{value if value.isdecimal() else value[0]}]{label}" for value, label in choices)
    valid = {value for value, _ in choices}
    shortcuts = {value[0]: value for value, _ in choices if value}

    while True:
        try:
            answer = (await read_prompt(f"{title} {labels}")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if not answer:
            continue
        if answer in valid:
            return answer
        if answer in shortcuts:
            return shortcuts[answer]


def build_select_app(title, choices, default_index=0, *, input=None, output=None, erase_when_done=True, **kwargs):
    panel = build_select_panel(title, choices, default_index, separate_header=False, **kwargs)
    return panel.standalone(input=input, output=output, erase_when_done=erase_when_done)

"""箭头选择菜单。

审批、`/resume` 选单、rollback 范围三处共用；`header` 是与菜单同生共死的瞬态
上下文（审批面板经 `ANSI(...)` 传进来）。
"""

from __future__ import annotations

from collections.abc import Callable

from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import AnyFormattedText, to_formatted_text
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout.containers import HSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension

from austere.tui import messages
from austere.tui.controls.modal import ModalPanel, ModalPresentation
from austere.tui.controls.transcript import ScrollableTextControl
from austere.tui.keys import KEY_ALTERNATIVE_SEP, digit_range, key
from austere.tui.layout import LABEL_SEP
from austere.tui.theme import GLYPHS


def build_select_panel(
    title: str,
    choices: list[tuple[str, str]],
    default_index: int = 0,
    *,
    on_cycle_approval_mode: Callable[[], bool] | None = None,
    cancel_hint: str | None = None,
    show_hint: bool = True,
    leading_blank: bool = False,
    header: AnyFormattedText | None = None,
    page_size: int | None = None,
    separate_header: bool = True,
    presentation: ModalPresentation = "docked",
) -> ModalPanel:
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
        if header is not None and not separate_header:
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
            enter = key("enter")
            # 数字范围的写法与「任选其一」的连接符都取自 `keys.py`：这一行与
            # /help 键位节写的是同一套排版，不能各拼各的。
            confirm_keys = f"{digit_range(digit_count)}{KEY_ALTERNATIVE_SEP}{enter}" if digit_count > 1 else enter
            parts = [messages.hint("controls.select.hint.confirm", keys=confirm_keys)]
            if effective_page_size is not None:
                parts.append(messages.hint("controls.select.hint.page", current=_page_index() + 1, total=_page_count()))
            if on_cycle_approval_mode is not None:
                parts.append(messages.hint("controls.select.hint.mode"))
            hint = cancel_hint or messages.text("controls.select.cancel")
            parts.append(messages.hint("controls.select.hint.cancel", hint=hint))
            fragments.append(("class:menu.hint", "  " + LABEL_SEP.join(parts)))
        return fragments

    control = FormattedTextControl(
        get_fragments,
        focusable=True,
        get_cursor_position=lambda: Point(x=0, y=selected - _visible_range()[0] + (2 if title else 0)),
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

    if on_cycle_approval_mode is not None:

        @kb.add("s-tab")
        def _toggle(event):
            if on_cycle_approval_mode():
                panel.complete(event, "approve")
            else:
                event.app.invalidate()

    menu = Window(
        content=control, always_hide_cursor=True, style="class:menu", dont_extend_height=True, height=Dimension(min=1)
    )
    container = menu
    if separate_header and header is not None:
        preview = ScrollableTextControl(header)
        container = HSplit([Window(preview, height=None), menu])

        @kb.add("pageup")
        def _preview_up(event):
            preview.scroll(-max(1, preview.height - 1))
            event.app.invalidate()

        @kb.add("pagedown")
        def _preview_down(event):
            preview.scroll(max(1, preview.height - 1))
            event.app.invalidate()

    panel = ModalPanel(container, control, kb, presentation=presentation)
    return panel


def build_select_app(title, choices, default_index=0, *, input=None, output=None, erase_when_done=True, **kwargs):
    panel = build_select_panel(title, choices, default_index, separate_header=False, **kwargs)
    return panel.standalone(input=input, output=output, erase_when_done=erase_when_done)

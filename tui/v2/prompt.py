"""v2 prompt input — 内部仍走 prompt_toolkit，但接口完全独立于 v1。

v2 own：独立的 PromptSession 实例，独立的 Style，独立的 key bindings。
"""

from __future__ import annotations

import asyncio
import sys

from prompt_toolkit import PromptSession
from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, WordCompleter
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

from tui.v2.state import (
    UI_STATUS_V2,
    is_approval_auto_v2,
    toggle_approval_auto_v2,
)
from tui.v2.theme import GLYPHS, PALETTE

_V2_COMMANDS = [
    "/help",
    "/exit",
    "/quit",
    "/messages",
    "/clear",
    "/stats",
    "/compact",
    "/summary",
    "/approval",
    "/tools",
    "/save",
    "/runs",
    "/resume",
]


PROMPT_STYLE = Style.from_dict(
    {
        "": "bg:default",
        "prompt": f"{PALETTE['accent']} bold",
        "muted": PALETTE["muted"],
        # 菜单使用输入箭头同色，不指定背景 = 用终端默认背景。
        "menu": "bg:default noreverse noinherit",
        "menu.title": f"{PALETTE['accent']} bold bg:default noreverse noinherit",
        "menu.selected": f"{PALETTE['accent']} bold bg:default noreverse noinherit",
        "menu.item": "ansiwhite bold bg:default noreverse noinherit",
        "menu.marker": f"{PALETTE['accent']} bold bg:default noreverse noinherit",
        "menu.hint": f"{PALETTE['accent']} bg:default noreverse noinherit",
        "selected": f"{PALETTE['accent']} bold bg:default noreverse noinherit",
        "toolbar.key": f"{PALETTE['accent']} bold",
        "toolbar.value": "ansiwhite bold",
        "toolbar.sep": f"{PALETTE['accent']}",
        "toolbar.hint": "ansiwhite",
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


class _V2CommandCompleter(Completer):
    def get_completions(self, document, complete_event):
        completer = WordCompleter(_V2_COMMANDS, ignore_case=True, sentence=True)
        yield from completer.get_completions(document, complete_event)


def _bottom_toolbar():
    approval = "auto" if is_approval_auto_v2() else "manual"
    sep = ("class:toolbar.sep", "  ·  ")
    return [
        ("class:toolbar.key", "mode "),
        ("class:toolbar.value", str(UI_STATUS_V2.get("mode", "react-v2"))),
        sep,
        ("class:toolbar.key", "provider "),
        ("class:toolbar.value", str(UI_STATUS_V2.get("provider", ""))),
        sep,
        ("class:toolbar.key", "approval "),
        ("class:toolbar.value", approval),
        sep,
        ("class:toolbar.hint", "Shift+Tab to toggle"),
    ]


def _key_bindings() -> KeyBindings:
    kb = KeyBindings()

    @kb.add("s-tab")
    def _toggle(event):
        toggle_approval_auto_v2()
        event.app.invalidate()

    return kb


_session: PromptSession | None = None


def _get_session() -> PromptSession:
    global _session
    if _session is None:
        _session = PromptSession(
            completer=_V2CommandCompleter(),
            history=InMemoryHistory(),
            auto_suggest=AutoSuggestFromHistory(),
            complete_while_typing=True,
            style=PROMPT_STYLE,
            bottom_toolbar=_bottom_toolbar,
            key_bindings=_key_bindings(),
        )
    return _session


async def read_prompt_v2(label: str = "") -> str:
    """读取一行用户输入。

    在 TTY 下，输入区会被一条上横线 / 一条下横线包夹，形成视觉「输入框」：
        ─────────────────────
        ›  user typed here
        ─────────────────────

    可选 `label` 用于 feedback 等次级提示，正常对话留空。
    """
    if not sys.stdin.isatty():
        prefix = f"{GLYPHS['prompt_prefix']} {label} " if label else f"{GLYPHS['prompt_prefix']} "
        return await asyncio.to_thread(input, prefix)

    from tui.v2.console import get_console
    from tui.v2.layout import section_rule

    console = get_console()
    console.print(section_rule())

    session = _get_session()
    prompt_text: list[tuple[str, str]] = [("class:prompt", f"{GLYPHS['prompt_prefix']} ")]
    if label:
        prompt_text.append(("class:muted", f"{label} "))

    try:
        return await session.prompt_async(prompt_text)
    finally:
        console.print(section_rule())


async def select_prompt_v2(
    title: str,
    choices: list[tuple[str, str]],
    default_index: int = 0,
) -> str | None:
    """箭头/Enter 选择菜单。"""
    if not choices:
        raise ValueError("select_prompt_v2 requires at least one choice")

    if not sys.stdin.isatty():
        return await _select_fallback(title, choices)

    app = _build_select_app(title, choices, default_index)
    return await app.run_async()


def _build_select_app(
    title: str,
    choices: list[tuple[str, str]],
    default_index: int = 0,
) -> Application[str | None]:
    selected = max(0, min(default_index, len(choices) - 1))
    kb = KeyBindings()

    def get_fragments() -> AnyFormattedText:
        fragments: list[tuple[str, str]] = [
            ("class:menu.title", f"  {title}\n"),
            ("", "\n"),
        ]
        for i, (_value, label) in enumerate(choices):
            if i == selected:
                fragments.append(("class:menu.marker", "  ▎ "))
                fragments.append(("class:menu.selected", f" {label} "))
            else:
                fragments.append(("class:muted", "    "))
                fragments.append(("class:menu.item", f" {label} "))
            fragments.append(("", "\n"))
        fragments.append(("", "\n"))
        fragments.append(
            (
                "class:menu.hint",
                "  ↑↓ select  ·  Enter confirm  ·  Shift+Tab auto-approve  ·  Ctrl-C cancel",
            )
        )
        return fragments

    control = FormattedTextControl(get_fragments, focusable=True)

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal selected
        selected = (selected - 1) % len(choices)
        event.app.invalidate()

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal selected
        selected = (selected + 1) % len(choices)
        event.app.invalidate()

    @kb.add("enter")
    def _confirm(event):
        event.app.exit(result=choices[selected][0])

    @kb.add("c-c")
    def _cancel(event):
        event.app.exit(result=None)

    @kb.add("s-tab")
    def _toggle(event):
        toggle_approval_auto_v2()
        if is_approval_auto_v2():
            event.app.exit(result="approve")
        else:
            event.app.invalidate()

    return Application(
        layout=Layout(Window(content=control, always_hide_cursor=True, style="class:menu")),
        key_bindings=kb,
        style=PROMPT_STYLE,
        full_screen=False,
        erase_when_done=True,
    )


async def _select_fallback(title: str, choices: list[tuple[str, str]]) -> str | None:
    labels = " ".join(f"[{value[0]}]{label}" for value, label in choices)
    valid = {value for value, _ in choices}
    shortcuts = {value[0]: value for value, _ in choices if value}

    while True:
        try:
            answer = (await read_prompt_v2(f"{title} {labels}")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if not answer:
            continue
        if answer in valid:
            return answer
        if answer in shortcuts:
            return shortcuts[answer]

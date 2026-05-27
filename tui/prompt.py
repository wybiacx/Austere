"""Prompt input helpers."""

import asyncio
import sys

from prompt_toolkit import PromptSession
from prompt_toolkit.application import Application
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl

from tui.style import (
    COMMAND_COMPLETER,
    UI_STYLE,
    bottom_toolbar,
    is_approval_auto,
    toggle_approval_auto,
)

_prompt_session: PromptSession | None = None


def make_prompt_key_bindings() -> KeyBindings:
    kb = KeyBindings()

    @kb.add("s-tab")
    def _toggle_approval_mode(event):
        toggle_approval_auto()
        event.app.invalidate()

    return kb


def make_prompt_session() -> PromptSession:
    return PromptSession(
        completer=COMMAND_COMPLETER,
        history=InMemoryHistory(),
        auto_suggest=AutoSuggestFromHistory(),
        complete_while_typing=True,
        style=UI_STYLE,
        bottom_toolbar=bottom_toolbar,
        key_bindings=make_prompt_key_bindings(),
    )


async def read_prompt(prompt_text: str) -> str:
    """Read one interactive line with better wide-character editing support."""
    global _prompt_session
    if sys.stdin.isatty():
        if _prompt_session is None:
            _prompt_session = make_prompt_session()
        return await _prompt_session.prompt_async([("class:prompt", prompt_text)])
    return await asyncio.to_thread(input, prompt_text)


async def select_prompt(
    title: str,
    choices: list[tuple[str, str]],
    default_index: int = 0,
) -> str | None:
    """Select one option with arrow keys in TTY, or typed fallback otherwise."""
    if not choices:
        raise ValueError("select_prompt requires at least one choice")

    if not sys.stdin.isatty():
        return await _select_prompt_fallback(title, choices)

    app = build_select_prompt_app(title, choices, default_index)
    return await app.run_async()


def build_select_prompt_app(
    title: str,
    choices: list[tuple[str, str]],
    default_index: int = 0,
) -> Application[str | None]:
    """Build the interactive selection app. Split out for construction tests."""
    if not choices:
        raise ValueError("build_select_prompt_app requires at least one choice")

    selected = max(0, min(default_index, len(choices) - 1))
    kb = KeyBindings()

    def get_fragments() -> AnyFormattedText:
        fragments: list[tuple[str, str]] = [
            ("class:prompt", title),
            ("", "\n"),
        ]
        for i, (_value, label) in enumerate(choices):
            marker = ">" if i == selected else " "
            style = "class:menu.selected" if i == selected else ""
            fragments.extend(
                [
                    (style, f" {marker} {label} "),
                    ("", "\n"),
                ]
            )
        fragments.append(
            (
                "class:muted",
                "↑/↓ 选择，Enter 确认，Shift+Tab 自动授权并执行，Ctrl-C 取消",
            )
        )
        return fragments

    control = FormattedTextControl(get_fragments, focusable=True)

    @kb.add("up")
    @kb.add("k")
    def _select_previous(event):
        nonlocal selected
        selected = (selected - 1) % len(choices)
        event.app.invalidate()

    @kb.add("down")
    @kb.add("j")
    def _select_next(event):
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
    def _toggle_auto_approval(event):
        toggle_approval_auto()
        if is_approval_auto():
            event.app.exit(result="approve")
        else:
            event.app.invalidate()

    return Application(
        layout=Layout(Window(content=control, always_hide_cursor=True)),
        key_bindings=kb,
        style=UI_STYLE,
        full_screen=False,
        erase_when_done=True,
    )


async def _select_prompt_fallback(title: str, choices: list[tuple[str, str]]) -> str | None:
    labels = " ".join(f"[{value[0]}]{label}" for value, label in choices)
    valid = {value for value, _label in choices}
    shortcuts = {value[0]: value for value, _label in choices if value}

    while True:
        try:
            answer = (await read_prompt(f"{title} {labels}> ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None

        if not answer:
            continue
        if answer in valid:
            return answer
        if answer in shortcuts:
            return shortcuts[answer]

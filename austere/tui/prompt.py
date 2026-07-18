"""Reusable prompt_toolkit pieces shared by TerminalAdapter.

Only data and stateless helpers live here. Session lifecycle, key bindings,
and the read/select entry points belong to TerminalAdapter so they can hold
per-session state instead of module globals.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.completion import Completer, WordCompleter
from prompt_toolkit.formatted_text import AnyFormattedText, to_formatted_text
from prompt_toolkit.history import FileHistory, History, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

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
        # Execution status row + streaming tool-output tail (the live region).
        "toolbar.spinner": f"{PALETTE['accent']} bold",
        "toolbar.done": f"{PALETTE['success']} bold",
        "toolbar.canceled": f"{PALETTE['warning']} bold",
        "toolbar.status": PALETTE["muted"],
        "toolbar.tool.line": PALETTE["muted"],
        "toolbar.tool.stderr": f"{PALETTE['warning']}",
        # Horizontal rules bracketing the persistent input box.
        "rule": f"{PALETTE['subtle']} noreverse noinherit",
        # Queued type-ahead lines shown above the input box.
        "pending.marker": f"{PALETTE['accent']} noreverse noinherit",
        "pending": f"{PALETTE['muted']} noreverse noinherit",
        "toolbar.ctx.empty": PALETTE["subtle"],
        "toolbar.ctx.low": f"{PALETTE['success']} bold",
        "toolbar.ctx.mid": f"{PALETTE['warning']} bold",
        "toolbar.ctx.high": f"{PALETTE['warning']} bold",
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
    digit_count = min(len(choices), 9)
    kb = KeyBindings()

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
        for i, (_value, label) in enumerate(choices):
            if i == selected:
                fragments.append(("class:menu.marker", f"  {GLYPHS['menu_cursor']} "))
                fragments.append(("class:menu.selected", f" {label} "))
            else:
                fragments.append(("class:muted", "    "))
                fragments.append(("class:menu.item", f" {label} "))
            fragments.append(("", "\n"))
        if show_hint:
            fragments.append(("", "\n"))
            confirm_keys = f"1-{digit_count} / Enter" if digit_count > 1 else "Enter"
            parts = [f"{confirm_keys} confirm"]
            if on_cycle_approval_mode is not None:
                parts.append("Shift+Tab mode")
            parts.append(f"Esc {cancel_hint}")
            fragments.append(("class:menu.hint", "  " + " · ".join(parts)))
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
    @kb.add("escape")
    def _cancel(event):
        event.app.exit(result=None)

    # Digit keys pick the numbered option directly (one keystroke to confirm).
    for digit_index in range(digit_count):

        @kb.add(str(digit_index + 1))
        def _pick(event, index=digit_index):
            event.app.exit(result=choices[index][0])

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


def _build_multi_select_app(
    title: str,
    choices: list[tuple[str, str]],
    default_selected: set[str] | None = None,
    *,
    done_value: str | None = None,
    erase_when_done: bool = True,
    show_hint: bool = True,
    leading_blank: bool = False,
    input=None,
    output=None,
) -> Application[list[str] | None]:
    selected_index = 0
    checked = set(default_selected or set())
    values = [value for value, _label in choices]
    digit_count = min(len(choices), 9)
    kb = KeyBindings()

    def get_fragments() -> AnyFormattedText:
        fragments: list[tuple[str, str]] = []
        if leading_blank:
            fragments.append(("", "\n"))
        fragments.extend(
            [
                ("class:menu.title", f"  {title}\n"),
                ("", "\n"),
            ]
        )
        for i, (value, label) in enumerate(choices):
            mark = "✓" if value == done_value else "☑" if value in checked else "☐"
            if i == selected_index:
                fragments.append(("class:menu.marker", f"  {GLYPHS['menu_cursor']} "))
                fragments.append(("class:menu.selected", f" {mark} {label} "))
            else:
                fragments.append(("class:muted", "    "))
                fragments.append(("class:menu.item", f" {mark} {label} "))
            fragments.append(("", "\n"))
        if show_hint:
            fragments.append(("", "\n"))
            toggle_keys = f"Space/1-{digit_count}" if digit_count > 1 else "Space"
            fragments.append(
                (
                    "class:menu.hint",
                    f"  ↑↓ select · Enter toggle/done · {toggle_keys} toggle · Esc cancel",
                )
            )
        return fragments

    control = FormattedTextControl(get_fragments, focusable=True)

    @kb.add("up")
    @kb.add("k")
    def _up(event):
        nonlocal selected_index
        selected_index = (selected_index - 1) % len(choices)
        event.app.invalidate()

    @kb.add("down")
    @kb.add("j")
    def _down(event):
        nonlocal selected_index
        selected_index = (selected_index + 1) % len(choices)
        event.app.invalidate()

    def _toggle_index(event, index: int) -> None:
        nonlocal selected_index
        selected_index = index
        value = values[index]
        if value != done_value:
            if value in checked:
                checked.remove(value)
            else:
                checked.add(value)
        event.app.invalidate()

    def _confirm_result(event) -> None:
        event.app.exit(result=[value for value in values if value in checked])

    @kb.add(" ")
    def _toggle(event):
        _toggle_index(event, selected_index)

    @kb.add("enter")
    def _confirm(event):
        if values[selected_index] == done_value:
            _confirm_result(event)
            return
        _toggle_index(event, selected_index)

    # Digit keys toggle the numbered option; the done row's digit confirms.
    for digit_index in range(digit_count):

        @kb.add(str(digit_index + 1))
        def _pick(event, index=digit_index):
            if values[index] == done_value:
                _confirm_result(event)
                return
            _toggle_index(event, index)

    @kb.add("c-c")
    @kb.add("escape")
    def _cancel(event):
        event.app.exit(result=None)

    return Application(
        layout=Layout(Window(content=control, always_hide_cursor=True, style="class:menu")),
        key_bindings=kb,
        style=PROMPT_STYLE,
        full_screen=False,
        erase_when_done=erase_when_done,
        input=input,
        output=output,
    )

"""prompt_toolkit styles and shared status for the REPL TUI."""

from prompt_toolkit.completion import Completer, WordCompleter
from prompt_toolkit.styles import Style

THINKING_STYLE = "\033[2m\033[48;5;235m"
RESET_STYLE = "\033[0m"

UI_STATUS = {
    "mode": "react",
    "provider": "",
    "model": "",
    "stream": False,
    "mcp": False,
    "approval_auto": False,
}

_REACT_COMMANDS = [
    "/help",
    "/exit",
    "/quit",
    "/messages",
    "/clear",
    "/stats",
]

_REACT_V2_COMMANDS = [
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
]


class StatusCommandCompleter(Completer):
    def get_completions(self, document, complete_event):
        words = _REACT_V2_COMMANDS if UI_STATUS.get("mode") == "react-v2" else _REACT_COMMANDS
        completer = WordCompleter(words, ignore_case=True, sentence=True)
        yield from completer.get_completions(document, complete_event)


COMMAND_COMPLETER = StatusCommandCompleter()

UI_STYLE = Style.from_dict(
    {
        "prompt": "ansigreen bold",
        "toolbar": "bg:#303030 #d0d0d0",
        "toolbar.key": "bg:#303030 #8be9fd",
        "toolbar.value": "bg:#303030 #ffffff bold",
        "border": "#5f87ff",
        "title": "#8be9fd bold",
        "muted": "#808080",
        "ok": "ansigreen bold",
        "warn": "ansiyellow bold",
        "error": "ansired bold",
        "phase": "ansimagenta bold",
        "event": "ansicyan bold",
        "tool": "ansiyellow",
        "tool.box": "#5f87ff",
        "tool.name": "ansiyellow bold",
        "tool.meta": "#9ca3af",
        "tool.result": "#e6e6e6",
        "menu.selected": "reverse",
        "reasoning": "#a0a0a0",
        "cmd": "ansigreen bold",
        "markdown.heading": "#8be9fd bold",
        "markdown.list.marker": "ansiyellow bold",
        "markdown.number": "ansiyellow bold",
        "markdown.quote": "#9ca3af italic",
        "markdown.code": "bg:#262626 #e6e6e6",
        "markdown.code.border": "#808080",
        "markdown.inline-code": "bg:#303030 #f1fa8c",
        "markdown.bold": "bold",
        "markdown.rule": "#5f87ff",
        "markdown.table.border": "#5f87ff",
        "markdown.table.header": "ansicyan bold",
        "markdown.table.cell": "#e6e6e6",
        "diff.header": "ansicyan bold",
        "diff.hunk": "ansimagenta",
        "diff.add": "ansigreen",
        "diff.remove": "ansired",
        "diff.context": "#e6e6e6",
    }
)


def set_ui_status(**kwargs) -> None:
    UI_STATUS.update(kwargs)


def toggle_approval_auto() -> bool:
    UI_STATUS["approval_auto"] = not UI_STATUS["approval_auto"]
    return UI_STATUS["approval_auto"]


def is_approval_auto() -> bool:
    return bool(UI_STATUS["approval_auto"])


def bottom_toolbar():
    stream = "stream" if UI_STATUS["stream"] else "sync"
    tools = "mcp" if UI_STATUS["mcp"] else "local-tools"
    approval = "auto-approve" if is_approval_auto() else "manual-approval"
    return [
        ("class:toolbar", " "),
        ("class:toolbar.key", "mode "),
        ("class:toolbar.value", UI_STATUS["mode"]),
        ("class:toolbar", "  "),
        ("class:toolbar.value", stream),
        ("class:toolbar", "  "),
        ("class:toolbar.value", tools),
        ("class:toolbar", "  "),
        ("class:toolbar.key", "approval "),
        ("class:toolbar.value", approval),
        ("class:toolbar", "  Tab commands  Shift+Tab approval"),
    ]

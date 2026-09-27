"""工具显示名：curated 映射表与 display_tool_name，及消费它的单行原语。"""

from __future__ import annotations

from rich.text import Text

from austere.tui.layout.text import LABEL_SEP

# Display labels for the KNOWN first-party tools only. Unknown or external
# (MCP) tools keep their raw registered name — the transform is a curated
# allow-list, never a lossy generic rule. This matters because the label feeds
# approval titles, safety review, crash-recovery audit records, and history
# replay: a generic PascalCase rule would conflate distinct tools (an MCP
# `write` and the first-party `write_file` both → "Write"; `getURL`/`geturl` →
# one label), so the user could no longer tell which tool was approved or run.
# Keeping unknown names raw guarantees an injective, unambiguous mapping. The
# LLM-facing tool name is untouched — this is a terminal-display transform only.
# Debug listings (/tools, /history) intentionally show the raw registered name.
# tests/tui/test_tool_renderers_registry.py asserts every registered renderer
# is mapped.
_TOOL_DISPLAY_NAMES = {
    # filesystem
    "read_file": "Read",
    "write_file": "Write",
    "update_file": "Update",
    "find_files": "Find",
    "list_directory": "List",
    "file_info": "FileInfo",
    # rg/grep are the same search tool picked by environment; one shared label.
    "grep": "Search",
    "rg": "Search",
    # execution
    "bash": "Bash",
    "shell": "Shell",
    "run_bash": "RunBash",
    "bash_output": "BashOutput",
    "shell_output": "ShellOutput",
    "bash_kill": "BashKill",
    "shell_kill": "ShellKill",
    # git (read-only)
    "git_status": "GitStatus",
    "git_log": "GitLog",
    "git_diff": "GitDiff",
    "git_show": "GitShow",
    "git_refs": "GitRefs",
    # safe utilities
    "calculator": "Calculator",
    "calculate": "Calculate",
    "get_current_time": "GetCurrentTime",
    "text_count": "TextCount",
    "date_math": "DateMath",
    "hash_text": "HashText",
    "json_parse": "JsonParse",
    "regex_match": "RegexMatch",
    "web_search": "WebSearch",
    "web_fetch": "WebFetch",
    # skill / tasks / plan / user
    "skill": "Skill",
    "task_create": "TaskCreate",
    "task_list": "TaskList",
    "task_get": "TaskGet",
    "task_update": "TaskUpdate",
    "reminder_create": "ReminderCreate",
    "reminder_list": "ReminderList",
    "reminder_cancel": "ReminderCancel",
    "enter_plan_mode": "EnterPlanMode",
    "exit_plan_mode": "ExitPlanMode",
    "write_plan": "WritePlan",
    "update_plan": "UpdatePlan",
    "ask_user_question": "AskUserQuestion",
    # subagent
    "explore": "Explore",
    "subagent_kill": "SubagentKill",
}

# The set of first-party labels. An external tool whose raw name lands on one of
# these gets an explicit `(external)` marker so it can never be read as the
# first-party tool that owns the label (see display_tool_name).
_RESERVED_LABELS = frozenset(_TOOL_DISPLAY_NAMES.values())


def display_tool_name(raw: str) -> str:
    """Human-facing tool label.

    Known first-party tools get a curated short/PascalCase label; unknown or
    external (MCP) tools keep their raw registered name so approval, safety
    review, and audit records never conflate two distinct tools. In the rare
    case an external tool's raw name equals a first-party label verbatim (e.g.
    an MCP tool literally named ``Write``), it is marked ``Write (external)`` so
    the two stay distinguishable everywhere the label is shown.
    """
    alias = _TOOL_DISPLAY_NAMES.get(raw)
    if alias is not None:
        return alias
    if raw in _RESERVED_LABELS:
        return f"{raw} (external)"
    return raw


def status_line(status: str, name: str, *, extra: str = "") -> Text:
    """工具完成后的单行汇总，例：`Read · ok`。"""
    text = Text()
    text.append(display_tool_name(name), style="label.tool")
    text.append(LABEL_SEP, style="muted")
    style_map = {
        "ok": "success",
        "denied": "warning",
    }
    text.append(status, style=style_map.get(status, "danger"))
    if extra:
        text.append(LABEL_SEP, style="muted")
        text.append(extra, style="muted")
    return text


def info_line(name: str, *, extra: str = "") -> Text:
    """成功回显：`name [· extra]`，不打状态词。

    Unix 命令行哲学：正常运行不喊「ok」，call block 已表明 agent 做了什么，
    成功结果只呈现内容本身。错误/denied 仍走 `status_line` 保留响亮状态词。
    """
    text = Text()
    text.append(display_tool_name(name), style="label.tool")
    if extra:
        text.append(LABEL_SEP, style="muted")
        text.append(extra, style="muted")
    return text

"""v2 layout primitives — left-rule + indent grammar, no boxed panels.

所有 events / tool renderer 通过这里取布局原语，禁止在调用方手画 `╭─` `▎` 等。
"""

from __future__ import annotations

from collections.abc import Iterable

from rich.console import Console, ConsoleOptions, Group, RenderableType, RenderResult
from rich.rule import Rule
from rich.segment import Segment
from rich.table import Table
from rich.text import Text

from austere.tui.theme import GLYPHS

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


# Operand/action noun per read-only tally chip, so the 2b summary reads as what
# was done (`Read 3 files`, `Search 1 pattern`, `GitLog 2 commands`) rather than a
# bare tool count. Every read-only label maps to a noun. Keyed by display label;
# git_* subcommands (GitLog/GitDiff/…) all share the "command" noun.
_READ_ONLY_TALLY_NOUNS = {
    "Read": "file",
    "FileInfo": "file",
    "List": "dir",
    "Find": "glob",
    "Search": "pattern",
}


def read_only_tally_noun(label: str, count: int) -> str:
    """Noun (with leading space, pluralized) for a 2b tally chip.

    `("Read", 3)` → `" files"`, `("GitLog", 1)` → `" command"`. Empty only for an
    unmapped label (e.g. an external read-only tool with no known noun).
    """
    noun = _READ_ONLY_TALLY_NOUNS.get(label)
    if noun is None and label.startswith("Git"):
        noun = "command"
    if not noun:
        return ""
    return f" {noun}" if count == 1 else f" {noun}s"


# Tensed leading phrase per read-only tally chip. The live overlay shows the
# present participle while a read burst runs (`Reading 6 files`); the committed
# 2b line shows the past tense once it lands (`Read 6 files`). Keyed by display
# label; git_* subcommands keep their distinct label and take a Running/Ran
# prefix so the run subcommand stays visible.
_READ_ONLY_TALLY_TENSE = {
    "Read": ("Reading", "Read"),
    "FileInfo": ("Inspecting", "Inspected"),
    "List": ("Listing", "Listed"),
    "Find": ("Finding", "Found"),
    "Search": ("Searching", "Searched"),
}


def read_only_tally_verb(label: str, *, past: bool) -> str:
    """Tensed leading phrase for a 2b tally chip.

    `("Read", past=False)` → `"Reading"`, `("Read", past=True)` → `"Read"`,
    `("GitLog", past=True)` → `"Ran GitLog"`. Unknown labels (external read-only
    tools) fall back to the label verbatim.
    """
    verbs = _READ_ONLY_TALLY_TENSE.get(label)
    if verbs is not None:
        return verbs[1] if past else verbs[0]
    if label.startswith("Git"):
        return f"{'Ran' if past else 'Running'} {label}"
    return label


# How many of a read burst's latest ops the live region shows in detail. Shared
# so the two surfaces that show one cannot drift apart: the main agent's own
# read overlay (tally + these, + "+N more") and an exploration's live box (head
# + these), which renders a sub-run's reads in the very same grammar. Two is
# what makes the region say "still reading, here" without turning a long burst
# into a wall — the running total lives in the line above either way.
READ_BATCH_RECENT_OPS = 2


def format_elapsed(seconds: float) -> str:
    """turn 耗时展示：`59s` / `1m 27s`。spinner 行与 turn 完成标记共用。"""
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m {total % 60}s"


def left_ruled(
    body: RenderableType | str,
    *,
    rule_style: str = "left_rule",
    indent: int = 1,
) -> RenderableType:
    """左侧 1 字符竖条 + 缩进，作为分组语法。

    渲染规则：
      │  body row 1
      │  body row 2
    """
    if isinstance(body, str):
        body = Text.from_markup(body) if "[" in body else Text(body)

    return LeftRuled(body, rule_style=rule_style, indent=indent)


class LeftRuled:
    """Prefix every rendered body line with the same left rule glyph."""

    def __init__(
        self,
        body: RenderableType,
        *,
        rule_style: str = "left_rule",
        indent: int = 1,
    ) -> None:
        self.body = body
        self.rule_style = rule_style
        self.indent = max(0, indent)

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        body_width = max(1, options.max_width - 1 - self.indent)
        body_options = options.update(width=body_width, max_width=body_width)
        lines = console.render_lines(self.body, body_options, pad=False)
        if not lines:
            lines = [[]]

        rule_style = console.get_style(self.rule_style)
        spacer = Segment(" " * self.indent)
        for line in lines:
            yield Segment(GLYPHS["left_rule"], rule_style)
            yield spacer
            yield from line
            yield Segment.line()


def branch_ruled(
    body: RenderableType | str,
    *,
    glyph_style: str = "left_rule.tool",
) -> RenderableType:
    """命令→输出的树枝式分组:首行挂 `⎿ `，后续行 2 空格对齐。

    渲染样:
      ⎿ output row 1
        output row 2
    """
    if isinstance(body, str):
        body = Text.from_markup(body) if "[" in body else Text(body)
    return BranchRuled(body, glyph_style=glyph_style)


class BranchRuled:
    """Hang a body under a single `⎿` connector, aligning continuation lines.

    The first rendered line gets the `⎿ ` glyph; every later line gets a
    matching two-cell indent so the whole block reads as one branch off the
    line above it (a command's output, a result's detail).
    """

    def __init__(self, body: RenderableType, *, glyph_style: str = "left_rule.tool") -> None:
        self.body = body
        self.glyph_style = glyph_style

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        prefix_width = 2  # "⎿ "
        body_width = max(1, options.max_width - prefix_width)
        body_options = options.update(width=body_width, max_width=body_width)
        lines = console.render_lines(self.body, body_options, pad=False)
        if not lines:
            lines = [[]]

        glyph_style = console.get_style(self.glyph_style)
        first_prefix = Segment(GLYPHS["sub_item"] + " ", glyph_style)
        rest_prefix = Segment(" " * prefix_width)
        for index, line in enumerate(lines):
            yield first_prefix if index == 0 else rest_prefix
            yield from line
            yield Segment.line()


def microlabel(
    label: str,
    *,
    style: str = "label",
    suffix: str = "",
) -> Text:
    """小写微标签，例：`read_file` / `compact · summarizing`。

    主题 design rule：禁止 UPPERCASE 大喊。
    """
    text = Text(label, style=style)
    if suffix:
        text.append(f" {GLYPHS['label_sep']} ", style="muted")
        text.append(suffix, style=style)
    return text


def section_rule(label: str = "") -> RenderableType:
    """灰色细横线作为段落分隔。可选左上角标签。"""
    if not label:
        return Rule(style="rule", characters=GLYPHS["section_rule"])
    return Rule(
        Text(label, style="label"),
        style="rule",
        align="left",
        characters=GLYPHS["section_rule"],
    )


def labeled_block(
    label: str,
    body: RenderableType | str,
    *,
    label_style: str = "label",
    rule_style: str = "left_rule",
) -> RenderableType:
    """微标签 + 左竖条 body，工具调用主用此原语。

    渲染样：
      read_file
      │  path: austere.core/runtime/event.py
    """
    head = Text(label, style=label_style)
    return Group(head, left_ruled(body, rule_style=rule_style))


def key_value_lines(
    pairs: Iterable[tuple[str, str]],
    *,
    key_style: str = "tool.arg_key",
    val_style: str = "tool.arg_val",
) -> RenderableType:
    """工具参数的 key: value 多行展示，横向 2 字符 padding 让 key/value 呼吸。"""
    table = Table.grid(padding=(0, 2))
    table.add_column(style=key_style, no_wrap=True)
    table.add_column(style=val_style)
    for key, value in pairs:
        table.add_row(f"{key}:", value)
    return table


def status_line(status: str, name: str, *, extra: str = "") -> Text:
    """工具完成后的单行汇总，例：`Read · ok`。"""
    text = Text()
    text.append(display_tool_name(name), style="label.tool")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    style_map = {
        "ok": "success",
        "denied": "warning",
    }
    text.append(status, style=style_map.get(status, "danger"))
    if extra:
        text.append(f" {GLYPHS['label_sep']} ", style="muted")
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
        text.append(f" {GLYPHS['label_sep']} ", style="muted")
        text.append(extra, style="muted")
    return text

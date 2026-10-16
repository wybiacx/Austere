"""默认 locale（英语）的**词形**数据与复数类别规则。

这里只存**值**：名词的各复数形式、动作的现在分词/过去式词对。把数字或标签
变成短语的**规则**（词序、间隔、千位分隔）住在 `layout/counting.py`——目录存
值、代码存规则（见 doc/tui_contract.md §「值与规则的分工」）。

`plural_category` 是唯一的例外，它归 locale 而不归渲染层：一个名词在 n=2 时用
哪一栏是语言语法，不是排版取舍。gettext 的 `Plural-Forms:` 头同样把这条规则交给
翻译者写。类别键取 CLDR 词汇（`zero`/`one`/`two`/`few`/`many`/`other`），英语只
需要 `one` 与 `other`；将来接入俄语时，该 locale 自带 `few`/`many` 键与自己的
`plural_category`，调用点一行都不用改（D14）。

用户可见的整句条目住在同包的 `catalog.py`：改一个复数形式与改一句文案是两个
被读取的理由，一个 locale 因而是一个包而不是一个文件（不变量 14）。
"""

from __future__ import annotations

#: 计数短语的名词词形。键是**目录键**（渲染层持有的那个字符串），不是显示值——
#: `count_phrase(3, "diff line")` 取的是这里的 `other` 栏。多词名词整条成词，
#: 不靠「给最后一个词加 s」的形态学猜测：那在别的语言里未必成立。
PLURALS: dict[str, dict[str, str]] = {
    "background task": {"one": "background task", "other": "background tasks"},
    "byte": {"one": "byte", "other": "bytes"},
    "char": {"one": "char", "other": "chars"},
    "command": {"one": "command", "other": "commands"},
    "day": {"one": "day", "other": "days"},
    "diff line": {"one": "diff line", "other": "diff lines"},
    "dir": {"one": "dir", "other": "dirs"},
    "exploration": {"one": "exploration", "other": "explorations"},
    "file": {"one": "file", "other": "files"},
    "glob": {"one": "glob", "other": "globs"},
    "image": {"one": "image", "other": "images"},
    "item": {"one": "item", "other": "items"},
    "key": {"one": "key", "other": "keys"},
    "line": {"one": "line", "other": "lines"},
    "match": {"one": "match", "other": "matches"},
    "occurrence": {"one": "occurrence", "other": "occurrences"},
    "pattern": {"one": "pattern", "other": "patterns"},
    "reminder": {"one": "reminder", "other": "reminders"},
    "result": {"one": "result", "other": "results"},
    "shell": {"one": "shell", "other": "shells"},
    "skill": {"one": "skill", "other": "skills"},
    "step": {"one": "step", "other": "steps"},
    "subagent": {"one": "subagent", "other": "subagents"},
    "time": {"one": "time", "other": "times"},
    "token": {"one": "token", "other": "tokens"},
    "tool": {"one": "tool", "other": "tools"},
    "word": {"one": "word", "other": "words"},
}

#: 动作的 (现在分词, 过去式)。只读批次的两个表面各取一栏：live 浮层在读的过程中
#: 显示现在分词（`Reading 6 files`），提交后的 2b 行显示过去式（`Read 6 files`）。
#: 键是动作而非工具名——`Read` 与 `FileInfo` 是两个工具、两个动作，`git_log` 与
#: `git_diff` 是两个工具、同一个动作（`run`），映射由 `layout/counting.py` 做。
TENSES: dict[str, tuple[str, str]] = {
    "fetch": ("Fetching", "Fetched"),
    "find": ("Finding", "Found"),
    "inspect": ("Inspecting", "Inspected"),
    "list": ("Listing", "Listed"),
    "load": ("Loading", "Loaded"),
    "read": ("Reading", "Read"),
    "run": ("Running", "Ran"),
    "search": ("Searching", "Searched"),
    "update_plan": ("Updating plan", "Updated plan"),
    "write_plan": ("Writing plan", "Wrote plan"),
}


def plural_category(count: int) -> str:
    """英语的 CLDR 复数类别：1 是 `one`，其余（含 0 与负数）是 `other`。"""
    return "one" if count == 1 else "other"

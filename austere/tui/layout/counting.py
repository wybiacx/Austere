"""计数短语与时长：只读批次的名词/时态词表、批次展示数量策略、时长单一策略（turn 级表面、工具脚注与 /stats 共用）。"""

from __future__ import annotations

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


def format_duration(ms: int, *, locale: str | None = None) -> str:
    """时长展示的单一策略（D16 整秒制）：`0s` / `Nms` / `Ns` / `Nm Ns`。

    亚秒只在不足 1s 时以毫秒呈现；其余整秒截断，60s 起进分钟。turn 级表面
    （spinner、turn 完成标记、subagent 成本行）按整秒喂入以保持秒级粒度，
    工具脚注与 /stats 按原始毫秒喂入——粒度由调用方数据决定，格式策略只有
    这一份。`locale` 是 i18n 接口预留（阶段 9C 定来源），当前不参与分支。
    """
    del locale
    if ms <= 0:
        return "0s"
    if ms < 1000:
        return f"{ms}ms"
    total = ms // 1000
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m {total % 60}s"


def format_turn_duration(seconds: float, *, locale: str | None = None) -> str:
    """turn 级表面（spinner、turn 标记、面板行、subagent 成本）的整秒喂入口。

    D16 的「turn 级按整秒喂入」约定收拢在这一处：秒源直接传秒，毫秒源先除以
    1000。新的 turn 级表面一律走这里，避免调用点手写取整而静默漏出毫秒档。
    """
    return format_duration(int(seconds) * 1000, locale=locale)

"""计数短语与耗时：只读批次的名词/时态词表、批次展示数量策略、turn 耗时格式。"""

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


def format_elapsed(seconds: float) -> str:
    """turn 耗时展示：`59s` / `1m 27s`。spinner 行与 turn 完成标记共用。"""
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m {total % 60}s"

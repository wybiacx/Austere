"""紧凑批次：折叠、2b 摘要行、live 浮层，以及子代理动作行的同语法。

连续的只读调用与计划草稿写入共用一行 `Read 6 files · Updated plan 2 times`。
全屏历史中的批次原位更新，完成后默认收敛成 tally，完整调用明细保留给详情模式；
无保留式历史时仍只打印最终摘要。批次只是展示分组，不定义工具的风险或权限。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from rich.cells import cell_len
from rich.console import Group, RenderableType
from rich.text import Text

from austere.app.frontend import SUBAGENT_TOOL_CALL_MARKER
from austere.tui import messages
from austere.tui.blocks.activity import ToolActivity
from austere.tui.console import OutputMargin, get_console
from austere.tui.display import ReadBatchView, get_display
from austere.tui.layout import (
    LABEL_SEP,
    READ_BATCH_RECENT_OPS,
    count_phrase,
    display_tool_name,
    read_only_tally_noun_key,
    read_only_tally_verb,
)
from austere.tui.layout.animation import pulse_bullet_fragment
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.paths import _split_display_path, _tree_root
from austere.tui.stream.state import _ReadOnlyToolCall, get_event_stream_state
from austere.tui.theme import GLYPHS
from austere.tui.tools import ToolRenderContext, get_renderer
from austere.tui.tools.base import preview_value
from austere.tui.tools.renderers.filesystem import image_summary

_READ_ONLY_BATCH_TOOLS = frozenset(
    {
        "read_file",
        "list_directory",
        "grep",
        "rg",
        "find_files",
        "file_info",
        "skill",
        "write_plan",
        "update_plan",
        "git_status",
        "git_log",
        "git_diff",
        "git_show",
        "git_refs",
    }
)
_PATH_GROUP_TOOLS = frozenset({"read_file", "file_info"})

# Arguments a call's expanded target (`_expanded_target`, `_draft_lines`)
# already spells out. Everything else is listed after it as `key=value`, so a
# range or filter (`offset`, `glob`, `git_show`'s `path`) is never dropped.
_GIT_REPO_KEYS = frozenset({"repo_path"})
_TARGET_KEYS: dict[str, frozenset[str]] = {
    "read_file": frozenset({"file_path", "path"}),
    "file_info": frozenset({"file_path", "path"}),
    "grep": frozenset({"pattern", "path"}),
    "rg": frozenset({"pattern", "path"}),
    "list_directory": frozenset({"path", "depth"}),
    "find_files": frozenset({"path", "include"}),
    "skill": frozenset({"name"}),
    "write_plan": frozenset({"name", "content"}),
    "update_plan": frozenset({"name", "old_string", "new_string"}),
    "git_status": _GIT_REPO_KEYS,
    "git_log": _GIT_REPO_KEYS | {"ref", "max_count", "include_body"},
    "git_diff": _GIT_REPO_KEYS | {"staged", "from_ref", "to_ref", "stat", "path"},
    "git_show": _GIT_REPO_KEYS | {"ref", "stat"},
    "git_refs": _GIT_REPO_KEYS | {"ref_type"},
}
_DEFAULT_TARGET_KEYS = frozenset({"file_path", "path"})


@dataclass
class _ReadOnlyTreeItem:
    root: str
    name: str
    detail: str = ""


def is_read_only_batch_tool(name: str) -> bool:
    return name in _READ_ONLY_BATCH_TOOLS


def _flush_read_only_batch() -> None:
    # Drop the live overlay first, before the empty-batch guard: a failed/denied
    # lone read pops itself from the batch and THEN flushes, so the batch is
    # already empty here — without clearing first, its stale overlay would
    # linger after the error block is printed. clear_read_batch() is idempotent.
    get_display().clear_read_batch()
    state = get_event_stream_state()
    batch = state.read_only_batch
    block_id, state.read_batch_block_id = state.read_batch_block_id, None
    if not batch:
        if block_id is not None and get_console().transcript is not None:
            get_console().transcript.remove({block_id})
        return
    entries = list(batch)
    batch.clear()

    ok_entries = [entry for entry in entries if entry.status == "ok"]
    pending_entries = [entry for entry in entries if entry.status != "ok"]

    if ok_entries:
        summary = _render_read_only_batch(ok_entries)
        print_tool_renderable(summary, block_id=block_id, details=Group(summary, _read_batch_details(entries)))
        block_id = None
    for entry in pending_entries:
        ctx = ToolRenderContext(
            name=entry.name,
            arguments=entry.arguments,
            display_arguments=entry.display_arguments,
        )
        call = get_renderer(entry.name).render_call(ctx)
        print_tool_renderable(call, block_id=block_id, details=Group(call, _read_batch_details([entry])))
        block_id = None


def finish_single_read(ctx: ToolRenderContext, *, include_call=False) -> bool:
    state = get_event_stream_state()
    batch = state.read_only_batch
    if state.read_batch_block_id is None or len(batch) != 1 or _find_read_only_batch_call(ctx) != 0:
        return False
    renderer = get_renderer(ctx.name)
    result = renderer.render_result(ctx)
    call = [renderer.render_call(ctx)] if include_call else []
    shown = [result] if result is not None else []
    parts = call + shown
    batch[0].status = ctx.status or "ok"
    details = Group(*call, _read_batch_details(batch), *shown)
    print_tool_renderable(Group(*parts), block_id=state.read_batch_block_id, details=details)
    batch.clear()
    state.read_batch_block_id = None
    get_display().clear_read_batch()
    return True


def _finish_read_only_batch_call(
    ctx: ToolRenderContext, renderable: RenderableType, *, bullet_style: str | None = None
) -> bool:
    index = _find_read_only_batch_call(ctx)
    if index is None:
        return False
    state = get_event_stream_state()
    entry = state.read_only_batch.pop(index)
    entry.status = ctx.status
    block_id = None
    if not state.read_only_batch:
        block_id, state.read_batch_block_id = state.read_batch_block_id, None
    _flush_read_only_batch()
    print_tool_renderable(
        renderable,
        block_id=block_id,
        bullet_style=bullet_style,
        details=Group(renderable, _read_batch_details([entry])),
    )
    return True


# Statuses that need no word in the expanded list: the call worked, or is
# still in flight.
_QUIET_STATUSES = frozenset({"ok", "started", ""})


def _read_batch_details(entries: list[_ReadOnlyToolCall]) -> Text:
    """The calls behind a read summary, for the expanded (Ctrl+O) view (D49).

    Hung under a `⎿` like any block output: one call per row, tool labels
    aligned, then the call's full target (`_expanded_target`). A plan draft
    lists its text under its row; a call that did not succeed names its
    status. Callers put the block's own summary line above this list, since
    expanded details replace the block.
    """
    labels = [display_tool_name(entry.name) for entry in entries]
    width = max((cell_len(label) for label in labels), default=0)
    body_indent = " " * (6 + width)
    text = Text()
    for index, (entry, label) in enumerate(zip(entries, labels, strict=True)):
        if index:
            text.append("\n")
        text.append(f"  {GLYPHS['sub_item']} " if index == 0 else "    ", style="tool_text")
        text.append(label + " " * (width - cell_len(label)), style="muted")
        image = image_summary(entry.image) if entry.image is not None else ""
        target = LABEL_SEP.join(part for part in (_expanded_target(entry), _extra_arguments(entry), image) if part)
        if target:
            text.append(f"  {target}", style="tool_text")
        if entry.status not in _QUIET_STATUSES:
            text.append(LABEL_SEP + entry.status, style="danger")
        for marker, line, style in _draft_lines(entry):
            text.append(f"\n{body_indent}{marker}{line}", style=style)
    return text


def _expanded_target(entry: _ReadOnlyToolCall) -> str:
    """Everything a call was aimed at, unabbreviated: the expanded view is where
    the full path, repository and pattern belong (the live overlay splits a
    path into root and leaf only to group a burst on one line)."""
    arguments = entry.display_arguments or entry.arguments
    path = str(arguments.get("file_path") or arguments.get("path") or "")
    item = _read_only_tree_item(entry)
    if entry.name in _PATH_GROUP_TOOLS:
        return path or item.detail
    if entry.name in ("grep", "rg"):
        return LABEL_SEP.join(part for part in (item.detail, path) if part)
    if entry.name in ("list_directory", "find_files"):
        return LABEL_SEP.join(part for part in (path or ".", item.detail) if part)
    if entry.name.startswith("git_"):
        repo = str(arguments.get("repo_path") or "")
        return LABEL_SEP.join(part for part in (repo if repo not in ("", ".") else "", item.detail) if part)
    return _read_only_target(item)


def _extra_arguments(entry: _ReadOnlyToolCall) -> str:
    """The call's remaining arguments as `key=value`, in the order given:
    whatever `_expanded_target` does not already show (D49 keeps arguments)."""
    arguments = entry.display_arguments or entry.arguments
    shown = _TARGET_KEYS.get(entry.name, _DEFAULT_TARGET_KEYS)
    return " ".join(f"{key}={preview_value(value)}" for key, value in arguments.items() if key not in shown)


def _draft_lines(entry: _ReadOnlyToolCall) -> list[tuple[str, str, str]]:
    """A plan draft's text under its row, as `(marker, line, style)`: the
    written plan as is, an edit as its removed and added lines. The summary
    never shows it (D35); the expanded view is where it is kept."""
    arguments = entry.arguments
    if entry.name == "write_plan":
        return [("", line, "muted") for line in str(arguments.get("content") or "").splitlines()]
    if entry.name == "update_plan":
        removed = [("- ", line, "diff.remove") for line in str(arguments.get("old_string") or "").splitlines()]
        added = [("+ ", line, "diff.add") for line in str(arguments.get("new_string") or "").splitlines()]
        return removed + added
    return []


def _render_read_only_batch(entries: list[_ReadOnlyToolCall]) -> RenderableType:
    # A single "2b" summary line: one `<Label N noun>` chip per read-only tool type,
    # ordered by first appearance. Path/pattern detail lives only in the live
    # overlay while the batch runs; the committed transcript keeps just the
    # tally so a long read burst collapses to one line. git_* fold into "Git".
    # The line never wraps — overflow crops with an ellipsis. The whole line is
    # muted (past tense, e.g. `Read 6 files · Searched 3 patterns`): a committed
    # read burst is quiet history, not an active tool call, so no accent hue.
    sep = LABEL_SEP
    line = Text(no_wrap=True, overflow="ellipsis")
    for index, (label, count) in enumerate(_read_only_tally(entries)):
        if index:
            line.append(sep, style="muted")
        phrase = read_only_tally_verb(label, past=True)
        line.append(f"{phrase} {count_phrase(count, read_only_tally_noun_key(label))}", style="muted")
    return line


def _read_only_tally(entries: list[_ReadOnlyToolCall]) -> list[tuple[str, int]]:
    """`(type label, count)` for the 2b summary, in first-appearance order.

    Each tool uses its display label — git subcommands stay distinct
    (git_log → GitLog, git_diff → GitDiff); grep/rg both → "Search".
    """
    counts: dict[str, int] = {}
    for entry in entries:
        label = _tally_label(entry)
        counts[label] = counts.get(label, 0) + 1
    return list(counts.items())


def _tally_label(entry: _ReadOnlyToolCall) -> str:
    # An image read is its own chip (`Read 1 image`): it put a picture, not
    # text, into the context (D57). Known only once the call completes.
    return "ReadImage" if entry.image is not None else display_tool_name(entry.name)


def _read_only_current_line(entry: _ReadOnlyToolCall) -> str:
    """Detailed one-op line for the live overlay: `Verb · root · detail`.

    The verb is present participle (`Reading · src · foo.py`) to match the live
    tally — the op is in flight while this line shows.
    """
    verb = read_only_tally_verb(display_tool_name(entry.name), past=False)
    target = _read_only_target(_read_only_tree_item(entry))
    return LABEL_SEP.join((verb, target)) if target else verb


def _read_only_target(item: _ReadOnlyTreeItem) -> str:
    """`root · detail` for one read-only call; a trivial root is left out.
    Shared by the live overlay and the expanded list so both name a call alike."""
    root = item.root if item.root not in ("", ".", "git") else ""
    return LABEL_SEP.join(part for part in (root, item.detail) if part)


def format_subagent_action(action: str) -> str:
    """One sub-run progress line, in the grammar the main agent gives its own reads.

    An exploration's trail is almost entirely read-only calls, and its raw form
    is `→ read_file({"file_path": "/abs/…", "offset": 1, "limit": 100})` — the
    very operation the main agent shows as `Reading · doc/ · frontend_int…`. Two
    live surfaces render that trail (the foreground exploration's output box and
    the expanded `subagent` group of a background one) and both come through here, so a
    delegated read reads like a read wherever it happens.

    Lives here, next to the batch it borrows from, rather than in the renderer
    registry: the grammar and its path shortening are this package's, and the
    tools package cannot import them back (stream depends on it, not the
    reverse).

    Anything else passes through verbatim — a denial, a node failure, or a call
    outside the read-only vocabulary has no such grammar to take.
    """
    parsed = _parse_subagent_tool_call(action)
    if parsed is None:
        return action
    name, arguments = parsed
    if not is_read_only_batch_tool(name):
        return action
    try:
        display = ToolRenderContext(name=name, arguments=arguments).arguments_for_display
        return _read_only_current_line(_ReadOnlyToolCall(name=name, arguments=arguments, display_arguments=display))
    except Exception:
        # Total by contract. These arguments are a sub-agent's raw model output
        # — TOOL_CALL_STARTED fires before the schema binds them, so a value of
        # the wrong type reaches here (`{"max_count": "many"}` → int()) — and
        # unlike the main agent's own reads, which take this line in an event
        # handler, both callers run inside a per-frame repaint. A bad value must
        # cost this line its grammar, not the whole live region every frame.
        # Nothing is swallowed silently: the fallback IS the raw line, so the
        # odd argument stays on screen.
        return action


def _parse_subagent_tool_call(action: str) -> tuple[str, dict[str, Any]] | None:
    """`→ name({json})` → `(name, arguments)`, or None when the line is not one.

    The grammar and its guarantee that the arguments parse are core's
    (SUBAGENT_TOOL_CALL_MARKER). A line that does not fit it is left to the
    caller verbatim instead of being guessed at.
    """
    if not action.startswith(SUBAGENT_TOOL_CALL_MARKER):
        return None
    name, sep, rest = action[len(SUBAGENT_TOOL_CALL_MARKER) :].partition("(")
    if not sep or not rest.endswith(")"):
        return None
    try:
        arguments = json.loads(rest[:-1])
    except ValueError:
        return None
    return (name, arguments) if isinstance(arguments, dict) else None


def _refresh_read_batch_overlay() -> None:
    """Push the running tally + latest ≤2 ops into the live overlay.

    ``recent`` is the last two calls in detail (oldest→newest); ``overflow`` is
    how many earlier calls are only counted in the tally, shown as "+N more".
    """
    batch = get_event_stream_state().read_only_batch
    recent = tuple(_read_only_current_line(entry) for entry in batch[-READ_BATCH_RECENT_OPS:])
    get_display().show_read_batch(
        ReadBatchView(
            summary=tuple(_read_only_tally(batch)),
            recent=recent,
            overflow=max(0, len(batch) - len(recent)),
        )
    )
    refresh_read_batch_history(content=True)


def refresh_read_batch_history(*, content=False) -> None:
    store = get_console().transcript
    state = get_event_stream_state()
    view = get_display().read_batch_view()
    if store is None or view is None or not state.read_only_batch:
        return
    if state.read_batch_block_id is None:
        state.read_batch_started = time.monotonic()
    elapsed = max(0.0, time.monotonic() - state.read_batch_started)
    heading = LABEL_SEP.join(
        f"{read_only_tally_verb(label, past=False)} {count_phrase(count, read_only_tally_noun_key(label))}"
        for label, count in view.summary
    )
    lines = view.recent + ((messages.text("live.more", count=view.overflow),) if view.overflow else ())
    body = ToolActivity(heading, elapsed, lines=lines, shimmer=True, lines_style="muted")
    style, glyph = pulse_bullet_fragment(elapsed)
    details = Group(Text(heading, style="muted"), _read_batch_details(state.read_only_batch))
    if state.read_batch_block_id is None:
        state.read_batch_block_id = print_tool_renderable(body, bullet_style=style.removeprefix("fg:"), details=details)
    else:
        wrapped = OutputMargin(
            body, get_console().output_margin_columns, marker=glyph, marker_style=style.removeprefix("fg:")
        )
        updates = {}
        if content:
            updates["details"] = (OutputMargin(details, get_console().output_margin_columns),)
        store.update(state.read_batch_block_id, (wrapped,), {}, content=content, **updates)


def _read_only_tree_item(entry: _ReadOnlyToolCall) -> _ReadOnlyTreeItem:
    arguments = entry.display_arguments or entry.arguments
    path = str(arguments.get("file_path") or arguments.get("path", ".") or ".")
    if entry.name in _PATH_GROUP_TOOLS:
        parent, leaf = _split_display_path(path)
        return _ReadOnlyTreeItem(root=_tree_root(parent or "."), name=entry.name, detail=leaf or path)
    if entry.name == "skill":
        return _ReadOnlyTreeItem(root="", name=entry.name, detail=str(arguments.get("name", "") or "?"))
    if entry.name in {"write_plan", "update_plan"}:
        return _ReadOnlyTreeItem(root="", name=entry.name, detail=str(arguments.get("name", "") or ""))
    if entry.name == "list_directory":
        depth = arguments.get("depth", 1)
        detail = messages.text("stream.read_batch.depth", depth=depth) if depth != 1 else ""
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=detail)
    if entry.name == "find_files":
        include = str(arguments.get("include", "*") or "*")
        detail = include if include != "*" else ""
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=detail)
    if entry.name in ("grep", "rg"):
        # 保留原始名,由 display_tool_name 统一映射成 "Search"(grep/rg 同用途)。
        pattern = str(arguments.get("pattern", "") or "")
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=pattern)
    if entry.name == "git_status":
        return _ReadOnlyTreeItem(root="git", name="git_status")
    if entry.name == "git_log":
        ref = str(entry.arguments.get("ref", "HEAD"))
        max_count = int(entry.arguments.get("max_count", 20) or 20)
        parts: list[str] = []
        if ref != "HEAD":
            parts.append(ref)
        if max_count != 20:
            parts.append(f"n={max_count}")
        if entry.arguments.get("include_body"):
            parts.append("include_body")
        return _ReadOnlyTreeItem(root="git", name="git_log", detail=" ".join(parts) if parts else "")
    if entry.name == "git_diff":
        staged = entry.arguments.get("staged")
        from_ref = str(entry.arguments.get("from_ref", ""))
        to_ref = str(entry.arguments.get("to_ref", ""))
        path = str(entry.arguments.get("path", "") or "")

        # 不再带注解:同一函数里 git_log 分支已声明过 `parts: list[str]`,
        # Cython 把带注解的赋值视为 C 级声明,同作用域重复声明会编译失败。
        parts = []
        if staged:
            parts.append("--staged")
        elif from_ref:
            parts.append(f"{from_ref}..{to_ref}" if to_ref else from_ref)
        if entry.arguments.get("stat"):
            parts.append("--stat")
        if path:
            parts.append(path)

        return _ReadOnlyTreeItem(root="git", name="git_diff", detail=" ".join(parts) if parts else "")
    if entry.name == "git_show":
        ref = str(entry.arguments.get("ref", "HEAD"))
        detail = f"{ref} --stat" if entry.arguments.get("stat") else ref
        return _ReadOnlyTreeItem(root="git", name="git_show", detail=detail)
    if entry.name == "git_refs":
        ref_type = str(entry.arguments.get("ref_type", "all"))
        detail = "" if ref_type == "all" else ref_type
        return _ReadOnlyTreeItem(root="git", name="git_refs", detail=detail)
    return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name)


def _find_read_only_batch_call(ctx: ToolRenderContext) -> int | None:
    batch = get_event_stream_state().read_only_batch
    for index in range(len(batch) - 1, -1, -1):
        entry = batch[index]
        if entry.name == ctx.name and entry.arguments == ctx.arguments and entry.status == "started":
            return index
    return None


def _remove_read_only_batch_call(name: str, arguments: Any) -> None:
    if not isinstance(arguments, dict):
        arguments = {}
    index = _find_read_only_batch_call(ToolRenderContext(name=name, arguments=arguments))
    if index is not None:
        get_event_stream_state().read_only_batch.pop(index)

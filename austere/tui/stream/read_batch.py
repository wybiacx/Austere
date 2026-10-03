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

from rich.console import Group, RenderableType
from rich.text import Text

from austere.core.tools.implementations.subagent import SUBAGENT_TOOL_CALL_MARKER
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
from austere.tui.tools import ToolRenderContext, get_renderer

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
        print_tool_renderable(
            _render_read_only_batch(ok_entries), block_id=block_id, details=_read_batch_details(entries)
        )
        block_id = None
    for entry in pending_entries:
        ctx = ToolRenderContext(
            name=entry.name,
            arguments=entry.arguments,
            display_arguments=entry.display_arguments,
        )
        print_tool_renderable(
            get_renderer(entry.name).render_call(ctx), block_id=block_id, details=_read_batch_details([entry])
        )
        block_id = None


def finish_single_read(ctx: ToolRenderContext, *, include_call=False) -> bool:
    state = get_event_stream_state()
    batch = state.read_only_batch
    if state.read_batch_block_id is None or len(batch) != 1 or _find_read_only_batch_call(ctx) != 0:
        return False
    renderer = get_renderer(ctx.name)
    result = renderer.render_result(ctx)
    parts = ([renderer.render_call(ctx)] if include_call else []) + ([result] if result is not None else [])
    batch[0].status = ctx.status or "ok"
    details = Group(_read_batch_details(batch), *([result] if result is not None else []))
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
        details=Group(_read_batch_details([entry]), renderable),
    )
    return True


def _read_batch_details(entries: list[_ReadOnlyToolCall]) -> Text:
    return Text(
        "\n".join(
            LABEL_SEP.join(
                (
                    display_tool_name(entry.name),
                    json.dumps(entry.display_arguments or entry.arguments, ensure_ascii=False, default=str),
                    entry.status,
                )
            )
            for entry in entries
        ),
        style="body",
    )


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
        label = display_tool_name(entry.name)
        counts[label] = counts.get(label, 0) + 1
    return list(counts.items())


def _read_only_current_line(entry: _ReadOnlyToolCall) -> str:
    """Detailed one-op line for the live overlay: `Verb · root · detail`.

    The verb is present participle (`Reading · src · foo.py`) to match the live
    tally — the op is in flight while this line shows.
    """
    item = _read_only_tree_item(entry)
    sep = LABEL_SEP
    parts = [read_only_tally_verb(display_tool_name(entry.name), past=False)]
    if item.root not in ("", ".", "git"):
        parts.append(item.root)
    if item.detail:
        parts.append(item.detail)
    return sep.join(parts)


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
        return _read_only_current_line(_ReadOnlyToolCall(name=name, arguments=arguments, display_arguments=arguments))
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
    body = ToolActivity(heading, elapsed, lines=lines, shimmer=True)
    style, glyph = pulse_bullet_fragment(elapsed)
    if state.read_batch_block_id is None:
        state.read_batch_block_id = print_tool_renderable(
            body, bullet_style=style.removeprefix("fg:"), details=_read_batch_details(state.read_only_batch)
        )
    else:
        wrapped = OutputMargin(
            body, get_console().output_margin_columns, marker=glyph, marker_style=style.removeprefix("fg:")
        )
        updates = {}
        if content:
            updates["details"] = (
                OutputMargin(_read_batch_details(state.read_only_batch), get_console().output_margin_columns),
            )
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

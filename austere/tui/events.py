"""Event dispatch for v2 typed events.

调用顺序：
- `on_event_v2(event)` 是 GraphEngine 的事件回调。
- 流类事件（THINKING_DELTA / TEXT_DELTA）走 DisplayManager。
- 其它事件先 `display.hide()` 提交当前 Live，再用 Rich Console 渲染。
- CONTENT 故意不渲染（参见 LLMNode：流式后还会汇总一份完整文本，重复打印会双倍）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from os import path as os_path
from typing import Any

from rich.console import Group, RenderableType
from rich.text import Text

from austere.core.runtime.event import Event, EventKind
from austere.tui.console import get_console
from austere.tui.display import get_display, reset_display
from austere.tui.layout import labeled_block, section_rule, status_line
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import ToolRenderContext, get_renderer

_READ_ONLY_BATCH_TOOLS = frozenset(
    {
        "read_file",
        "list_directory",
        "grep",
        "find_files",
        "file_info",
        "preview_update_file",
        "git_status",
        "git_log",
        "git_diff",
        "git_show",
        "git_refs",
    }
)
_PATH_GROUP_TOOLS = frozenset({"read_file", "file_info", "preview_update_file"})
_SUMMARY_ITEM_LIMIT = 5


@dataclass
class _ReadOnlyToolCall:
    name: str
    arguments: dict[str, Any]
    display_arguments: dict[str, Any]
    status: str = "started"


@dataclass
class _ReadOnlyTreeItem:
    root: str
    name: str
    detail: str = ""


def on_event_v2(event: Event) -> None:
    handler = _HANDLERS.get(event.kind)
    if handler is None:
        return
    handler(event)


def reset_event_stream_v2() -> None:
    _reset_read_only_batch()
    _reset_suppressed_update_file_result_diffs()
    reset_display()


def flush_event_stream_v2() -> None:
    _flush_read_only_batch()
    get_display().reset()


def suppress_next_update_file_result_diff(tool_name: str, arguments: dict[str, Any]) -> None:
    """Suppress the next live result diff after an update_file approval preview."""
    if tool_name != "update_file":
        return
    _suppressed_update_file_result_diffs.add(_tool_call_key(tool_name, arguments))


# ── streaming ────────────────────────────────────────────────────────────────


def _on_text_delta(event: Event) -> None:
    text = event.payload.get("text", "")
    if not text:
        return
    _flush_read_only_batch()
    display = get_display()
    if event.node_id == "plan_draft":
        display.show_thinking()
        return
    if event.node_id == "compact":
        # Compact output is internal context state. Keep the status rules visible,
        # but do not leak the generated summary into the user's transcript.
        return
    display.feed_markdown(text)


def _on_thinking_delta(_event: Event) -> None:
    _flush_read_only_batch()
    get_display().show_thinking()


def _on_llm_retrying(event: Event) -> None:
    _flush_read_only_batch()
    get_display().hide()
    delay = event.payload.get("delay_seconds")
    attempt = event.payload.get("attempt")
    max_retries = event.payload.get("max_retries")
    error_type = str(event.payload.get("error_type") or "network error")
    try:
        delay_text = f"{float(delay):g}"
    except (TypeError, ValueError):
        delay_text = "soon"
    text = Text("llm", style="label")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append("retry", style="warning")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append(f"network unstable; retrying in {delay_text}s {attempt}/{max_retries} ({error_type})", style="muted")
    _print_tool_renderable(text)


def _on_llm_stream_interrupted(event: Event) -> None:
    _flush_read_only_batch()
    get_display().hide()
    message = str(event.payload.get("message") or "model stream closed before completion")
    reason = str(event.payload.get("reason") or "")
    text = Text("llm", style="label")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append("interrupted", style="warning")
    text.append(f" {GLYPHS['label_sep']} ", style="muted")
    text.append(message, style="muted")
    if reason and reason != message:
        text.append(f" ({reason})", style="muted")
    _print_tool_renderable(text)


# ── tool lifecycle ───────────────────────────────────────────────────────────


def _on_tool_call_started(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload(event.payload)
    if _is_read_only_batch_tool(ctx.name):
        _read_only_batch.append(
            _ReadOnlyToolCall(
                name=ctx.name,
                arguments=dict(ctx.arguments),
                display_arguments=dict(ctx.arguments_for_display),
            )
        )
        return
    _flush_read_only_batch()
    _print_tool_renderable(get_renderer(ctx.name).render_call(ctx))


def _on_tool_call_completed(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload(event.payload)

    if _is_read_only_batch_tool(ctx.name):
        ok = ctx.status == "ok" or ctx.status == ""
        index = _find_read_only_batch_call(ctx)
        if ok:
            if index is not None:
                _read_only_batch[index].status = "ok"
            return
        if index is not None:
            _read_only_batch.pop(index)
        _flush_read_only_batch()
        _print_tool_renderable(get_renderer(ctx.name).render_call(ctx))
        _print_tool_result(ctx)
        return

    _flush_read_only_batch()
    if _consume_suppressed_update_file_result_diff(ctx):
        path = str(ctx.arguments_for_display.get("file_path", "?"))
        _print_tool_renderable(status_line("ok", "update_file", extra=path))
        return
    _print_tool_result(ctx)


def _print_tool_result(ctx: ToolRenderContext) -> None:
    renderable = get_renderer(ctx.name).render_result(ctx)
    if renderable is None:
        # quiet success paths are represented by the call line or the read-only
        # batch summary, so they do not need another result block.
        return
    _print_tool_renderable(renderable)


def _on_tool_denied(event: Event) -> None:
    get_display().hide()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
    _remove_read_only_batch_call(name, payload.get("arguments", {}))
    _flush_read_only_batch()
    text = str(payload.get("text", "") or "")
    body = Text(text or "(no reason)", style="warning")
    get_console().print(
        labeled_block(
            f"tool {GLYPHS['label_sep']} {name} {GLYPHS['label_sep']} denied",
            body,
            label_style="warning",
            rule_style="left_rule.warning",
        )
    )


def _on_tool_invocation_unknown(event: Event) -> None:
    get_display().hide()
    _flush_read_only_batch()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
    risk = str(payload.get("risk", "") or "unknown risk")
    reason = str(payload.get("reason", "") or "tool result is unknown")
    body = Text(
        f"{reason}. This call will not be retried automatically.",
        style="warning",
    )
    get_console().print(
        labeled_block(
            f"tool {GLYPHS['label_sep']} {name} {GLYPHS['label_sep']} unknown after crash {GLYPHS['label_sep']} {risk}",
            body,
            label_style="warning",
            rule_style="left_rule.warning",
        )
    )


def _on_policy_decided(event: Event) -> None:
    decision = event.payload.get("decision", "")
    if decision == "allow":
        return
    get_display().hide()
    _flush_read_only_batch()

    name = str(event.payload.get("name", "tool"))
    if decision == "require_approval" and event.payload.get("auto_approved"):
        approval_mode = str(event.payload.get("approval_mode", "") or "").replace("_", " ")
        suffix = f" {GLYPHS['label_sep']} {approval_mode}" if approval_mode else ""
        get_console().print(
            Text(
                f"policy {GLYPHS['label_sep']} {name} {GLYPHS['label_sep']} auto approved{suffix}",
                style="warning",
            )
        )
        return

    reason = event.payload.get("reason", "") or event.payload.get("rule", "")
    label_style, rule_style, title = {
        "require_approval": ("warning", "left_rule.warning", "review required"),
        "deny": ("danger", "left_rule.danger", "policy denied"),
    }.get(decision, ("warning", "left_rule.warning", f"policy · {decision}"))

    body = Text(str(reason) if reason else "(no reason)", style="muted")
    get_console().print(
        labeled_block(
            f"policy {GLYPHS['label_sep']} {name} {GLYPHS['label_sep']} {title}",
            body,
            label_style=label_style,
            rule_style=rule_style,
        )
    )


# ── node lifecycle ───────────────────────────────────────────────────────────


def _on_node_started(event: Event) -> None:
    if event.node_id != "tools":
        _flush_read_only_batch()
    if event.node_id != "compact":
        return
    get_display().hide()
    console = get_console()
    console.print()
    console.print(section_rule("compact · summarizing"))


def _on_node_completed(event: Event) -> None:
    _flush_read_only_batch()
    if event.node_id != "compact":
        return
    get_display().hide()
    console = get_console()
    console.print(section_rule("compact · done"))
    console.print()


def _on_node_failed(event: Event) -> None:
    get_display().hide()
    _flush_read_only_batch()
    node = event.node_id or "node"
    err = str(event.payload.get("error", "") or "")
    body = Text(err or "(no error message)", style="danger")
    get_console().print(
        labeled_block(
            f"node {GLYPHS['label_sep']} {node} {GLYPHS['label_sep']} failed",
            body,
            label_style="danger",
            rule_style="left_rule.danger",
        )
    )


# ── run lifecycle ───────────────────────────────────────────────────────────


def _on_run_completed(_event: Event) -> None:
    _flush_read_only_batch()
    get_display().hide()


_read_only_batch: list[_ReadOnlyToolCall] = []
_suppressed_update_file_result_diffs: set[str] = set()


def _tool_call_key(name: str, arguments: dict[str, Any]) -> str:
    return json.dumps(
        {"name": name, "arguments": arguments},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _reset_suppressed_update_file_result_diffs() -> None:
    _suppressed_update_file_result_diffs.clear()


def _consume_suppressed_update_file_result_diff(ctx: ToolRenderContext) -> bool:
    if ctx.name != "update_file":
        return False
    key = _tool_call_key(ctx.name, ctx.arguments)
    if key not in _suppressed_update_file_result_diffs:
        return False
    _suppressed_update_file_result_diffs.remove(key)
    return ctx.status == "ok"


def _is_read_only_batch_tool(name: str) -> bool:
    return name in _READ_ONLY_BATCH_TOOLS


def _reset_read_only_batch() -> None:
    _read_only_batch.clear()


def _flush_read_only_batch() -> None:
    if not _read_only_batch:
        return
    entries = list(_read_only_batch)
    _read_only_batch.clear()

    ok_entries = [entry for entry in entries if entry.status == "ok"]
    pending_entries = [entry for entry in entries if entry.status != "ok"]

    if ok_entries:
        _print_tool_renderable(_render_read_only_batch(ok_entries))
    for entry in pending_entries:
        ctx = ToolRenderContext(
            name=entry.name,
            arguments=entry.arguments,
            display_arguments=entry.display_arguments,
        )
        _print_tool_renderable(get_renderer(entry.name).render_call(ctx))


def _render_read_only_batch(entries: list[_ReadOnlyToolCall]) -> RenderableType:
    if len(entries) == 1:
        entry = entries[0]
        ctx = ToolRenderContext(
            name=entry.name,
            arguments=entry.arguments,
            display_arguments=entry.display_arguments,
        )
        return get_renderer(entry.name).render_call(ctx)

    head = Text()
    head.append("tools", style="label.tool")
    head.append(f" {GLYPHS['label_sep']} ", style="muted")
    head.append("read-only", style="label.tool")
    head.append(f" {GLYPHS['label_sep']} ", style="muted")
    head.append(f"{len(entries)} calls", style="muted")

    body = Text()
    for group_index, (root, rows) in enumerate(_read_only_tree_groups(entries)):
        if group_index:
            body.append("\n")
        body.append("  ")
        body.append(root, style="muted")
        for row_index, (name, detail) in enumerate(rows):
            body.append("\n  ")
            body.append("└─" if row_index == len(rows) - 1 else "├─", style="subtle")
            body.append(" ")
            body.append(name, style="label.tool")
            if detail:
                body.append(f" {GLYPHS['label_sep']} ", style="muted")
                body.append(detail, style="muted")
    return Group(head, body)


def _read_only_tree_groups(entries: list[_ReadOnlyToolCall]) -> list[tuple[str, list[tuple[str, str]]]]:
    groups: dict[str, dict[str, list[str]]] = {}
    for entry in entries:
        item = _read_only_tree_item(entry)
        groups.setdefault(item.root, {}).setdefault(item.name, []).append(item.detail)

    tree: list[tuple[str, list[tuple[str, str]]]] = []
    for root, tool_details in groups.items():
        rows = [(name, _join_items(details)) for name, details in tool_details.items()]
        tree.append((root, rows))
    return tree


def _read_only_tree_item(entry: _ReadOnlyToolCall) -> _ReadOnlyTreeItem:
    arguments = entry.display_arguments or entry.arguments
    path = str(arguments.get("file_path") or arguments.get("path", ".") or ".")
    if entry.name in _PATH_GROUP_TOOLS:
        parent = os_path.dirname(path)
        leaf = os_path.basename(path) or path
        return _ReadOnlyTreeItem(root=_tree_root(parent or "."), name=entry.name, detail=leaf)
    if entry.name == "list_directory":
        depth = arguments.get("depth", 1)
        detail = f"depth {depth}" if depth != 1 else ""
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=detail)
    if entry.name == "find_files":
        include = str(arguments.get("include", "*") or "*")
        detail = include if include != "*" else ""
        return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name, detail=detail)
    if entry.name == "grep":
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
        return _ReadOnlyTreeItem(root="git", name="git_log", detail=" ".join(parts) if parts else "")
    if entry.name == "git_diff":
        staged = entry.arguments.get("staged")
        from_ref = str(entry.arguments.get("from_ref", ""))
        to_ref = str(entry.arguments.get("to_ref", ""))
        path = str(entry.arguments.get("path", "") or "")

        parts: list[str] = []
        if staged:
            parts.append("--staged")
        elif from_ref:
            parts.append(f"{from_ref}..{to_ref}" if to_ref else from_ref)
        if path:
            parts.append(path)

        return _ReadOnlyTreeItem(root="git", name="git_diff", detail=" ".join(parts) if parts else "")
    if entry.name == "git_show":
        ref = str(entry.arguments.get("ref", "HEAD"))
        return _ReadOnlyTreeItem(root="git", name="git_show", detail=ref)
    if entry.name == "git_refs":
        ref_type = str(entry.arguments.get("ref_type", "all"))
        detail = "" if ref_type == "all" else ref_type
        return _ReadOnlyTreeItem(root="git", name="git_refs", detail=detail)
    return _ReadOnlyTreeItem(root=_tree_root(path), name=entry.name)


def _tree_root(path: str) -> str:
    if path in {"", "."}:
        return "."
    return path if path.endswith("/") else f"{path}/"


def _join_items(items: Any) -> str:
    values = [str(item) for item in items if str(item)]
    if len(values) <= _SUMMARY_ITEM_LIMIT:
        return ", ".join(values)
    shown = ", ".join(values[:_SUMMARY_ITEM_LIMIT])
    return f"{shown}, +{len(values) - _SUMMARY_ITEM_LIMIT} more"


def _find_read_only_batch_call(ctx: ToolRenderContext) -> int | None:
    for index in range(len(_read_only_batch) - 1, -1, -1):
        entry = _read_only_batch[index]
        if entry.name == ctx.name and entry.arguments == ctx.arguments and entry.status == "started":
            return index
    return None


def _remove_read_only_batch_call(name: str, arguments: Any) -> None:
    if not isinstance(arguments, dict):
        arguments = {}
    index = _find_read_only_batch_call(ToolRenderContext(name=name, arguments=arguments))
    if index is not None:
        _read_only_batch.pop(index)


def _print_tool_renderable(renderable: RenderableType) -> None:
    console = get_console()
    console.print(renderable)
    console.print()


# 注意：EventKind.CONTENT 不在此映射中。v2 LLMNode 在流式输出 TEXT_DELTA 之后
# 还会 emit CONTENT 携带完整文本作为汇总事件，TUI 已通过 TEXT_DELTA 渲染过，
# 再次渲染会重复。
_HANDLERS = {
    EventKind.TEXT_DELTA: _on_text_delta,
    EventKind.THINKING_DELTA: _on_thinking_delta,
    EventKind.LLM_RETRYING: _on_llm_retrying,
    EventKind.LLM_STREAM_INTERRUPTED: _on_llm_stream_interrupted,
    EventKind.TOOL_CALL_STARTED: _on_tool_call_started,
    EventKind.TOOL_CALL_COMPLETED: _on_tool_call_completed,
    EventKind.TOOL_DENIED: _on_tool_denied,
    EventKind.TOOL_INVOCATION_UNKNOWN: _on_tool_invocation_unknown,
    EventKind.POLICY_DECIDED: _on_policy_decided,
    EventKind.NODE_STARTED: _on_node_started,
    EventKind.NODE_COMPLETED: _on_node_completed,
    EventKind.NODE_FAILED: _on_node_failed,
    EventKind.RUN_PAUSED: _on_run_completed,
    EventKind.RUN_COMPLETED: _on_run_completed,
}

"""Event dispatch for v2 typed events.

调用顺序：
- `on_event_v2(event)` 是 GraphEngine 的事件回调。
- 流类事件（THINKING_DELTA / TEXT_DELTA）走 DisplayManager。
- 其它事件先 `display.hide()` 提交当前 Live，再用 Rich Console 渲染。
- CONTENT 故意不渲染（参见 LLMNode：流式后还会汇总一份完整文本，重复打印会双倍）。
"""

from __future__ import annotations

from rich.text import Text

from austere.core.runtime.event import Event, EventKind
from austere.tui.console import get_console
from austere.tui.display import get_display, reset_display
from austere.tui.layout import labeled_block, section_rule
from austere.tui.theme import GLYPHS
from austere.tui.tool_renderers import ToolRenderContext, get_renderer


def on_event_v2(event: Event) -> None:
    handler = _HANDLERS.get(event.kind)
    if handler is None:
        return
    handler(event)


def reset_event_stream_v2() -> None:
    reset_display()


# ── streaming ────────────────────────────────────────────────────────────────


def _on_text_delta(event: Event) -> None:
    text = event.payload.get("text", "")
    if not text:
        return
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
    get_display().show_thinking()


# ── tool lifecycle ───────────────────────────────────────────────────────────


def _on_tool_call_started(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload(event.payload)
    renderable = get_renderer(ctx.name).render_call(ctx)
    console = get_console()
    console.print(renderable)
    console.print()


def _on_tool_call_completed(event: Event) -> None:
    get_display().hide()
    ctx = ToolRenderContext.from_payload(event.payload)
    renderable = get_renderer(ctx.name).render_result(ctx)
    if renderable is None:
        # quiet（read_file 等成功路径）：不打额外空行，
        # _on_tool_call_started 已经留过 1 空行作收尾
        return
    console = get_console()
    console.print(renderable)
    console.print()


def _on_tool_denied(event: Event) -> None:
    get_display().hide()
    payload = event.payload
    name = str(payload.get("name", "") or "tool")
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
    if event.node_id != "compact":
        return
    get_display().hide()
    console = get_console()
    console.print()
    console.print(section_rule("compact · summarizing"))


def _on_node_completed(event: Event) -> None:
    if event.node_id != "compact":
        return
    get_display().hide()
    console = get_console()
    console.print(section_rule("compact · done"))
    console.print()


def _on_node_failed(event: Event) -> None:
    get_display().hide()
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
    get_display().hide()


# 注意：EventKind.CONTENT 不在此映射中。v2 LLMNode 在流式输出 TEXT_DELTA 之后
# 还会 emit CONTENT 携带完整文本作为汇总事件，TUI 已通过 TEXT_DELTA 渲染过，
# 再次渲染会重复。
_HANDLERS = {
    EventKind.TEXT_DELTA: _on_text_delta,
    EventKind.THINKING_DELTA: _on_thinking_delta,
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

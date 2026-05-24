"""v2 typed Event rendering for the terminal UI.

Renders core_v2.runtime.Event by EventKind. v1 三参数 on_event_styled 在
tui/events.py 中保持不变；本文件仅服务 core_v2 ReAct graph 入口。
"""

from __future__ import annotations

from core_v2.runtime.event import Event, EventKind
from core_v2.tools.approval import ToolApprovalResult
from core_v2.tools.invocation import ToolInvocation

from tui.events import format_tool_approval_detail, format_tool_result_preview
from tui.markdown import (
    flush_markdown_stream,
    format_tool_call,
    print_fragments,
    render_markdown_delta,
    reset_markdown_stream,
    rule,
)
from tui.prompt import read_prompt, select_prompt
from tui.style import RESET_STYLE, THINKING_STYLE, is_approval_auto


_DELTA_KINDS = (EventKind.TEXT_DELTA, EventKind.THINKING_DELTA)


def on_event_v2(event: Event) -> None:
    last_kind = getattr(on_event_v2, "_last_kind", None)
    is_delta = event.kind in _DELTA_KINDS
    was_delta = last_kind in _DELTA_KINDS

    if last_kind == EventKind.TEXT_DELTA and event.kind != EventKind.TEXT_DELTA:
        flush_markdown_stream()
    if (was_delta and not is_delta) or (was_delta and is_delta and event.kind != last_kind):
        print()
    on_event_v2._last_kind = event.kind

    handler = _HANDLERS.get(event.kind)
    if handler:
        handler(event)


def reset_event_stream_v2() -> None:
    reset_markdown_stream()
    if hasattr(on_event_v2, "_last_kind"):
        delattr(on_event_v2, "_last_kind")


# ── individual handlers ──────────────────────────────────────────────────────


def _on_text_delta(event: Event) -> None:
    text = event.payload.get("text", "")
    if not text:
        return
    if event.node_id == "compact":
        # compact 的输出不希望进 markdown 流，否则会和 LLM 主输出粘在一起
        print(text, end="", flush=True)
        return
    render_markdown_delta(text)


def _on_thinking_delta(event: Event) -> None:
    text = event.payload.get("text", "")
    if not text:
        return
    print(f"{THINKING_STYLE}{text}{RESET_STYLE}", end="", flush=True)


def _format_tool_call_payload(payload: dict) -> str:
    name = payload.get("name", "")
    arguments = payload.get("arguments", {})
    if isinstance(arguments, dict):
        import json

        arguments = json.dumps(arguments, ensure_ascii=False)
    return format_tool_call(f"{name}({arguments})")


def _on_tool_call_started(event: Event) -> None:
    detail = _format_tool_call_payload(event.payload)
    print_fragments([
        ("class:tool", "Tool Call: "),
        ("", detail),
        ("", "\n"),
    ])


def _on_tool_call_completed(event: Event) -> None:
    payload = event.payload
    status = payload.get("status", "")
    text = payload.get("text", "")
    preview = format_tool_result_preview(text)

    if preview.exit_code is not None:
        label = f"Tool Result [exit {preview.exit_code}]: "
        label_style = "class:ok" if preview.exit_code == 0 else "class:warn"
    elif status == "ok":
        label = "Tool Result: "
        label_style = "class:event"
    elif status == "denied":
        label = "Tool Denied: "
        label_style = "class:warn"
    else:
        label = f"Tool Result [{status}]: "
        label_style = "class:warn"

    print_fragments([
        (label_style, label),
        ("", "\n"),
        ("", preview.text),
        ("", "\n"),
    ])


def _on_tool_denied(event: Event) -> None:
    payload = event.payload
    name = payload.get("name", "")
    text = payload.get("text", "")
    print_fragments([
        ("class:warn", "Tool Denied: "),
        ("class:tool", name),
        ("", "  "),
        ("", text),
        ("", "\n"),
    ])


def _on_policy_decided(event: Event) -> None:
    decision = event.payload.get("decision", "")
    if decision == "allow":
        return
    print_fragments([
        ("class:event", f"Policy {decision}: "),
        ("class:tool", event.payload.get("name", "")),
        ("class:muted", f"  ({event.payload.get('reason', '') or event.payload.get('rule', '')})"),
        ("", "\n"),
    ])


def _on_node_started(event: Event) -> None:
    if event.node_id != "compact":
        return
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:phase", "[compact] "),
        ("", "summarizing conversation history…\n"),
    ])


def _on_node_completed(event: Event) -> None:
    if event.node_id != "compact":
        return
    print_fragments([
        ("class:phase", "[compact] "),
        ("class:ok", "done"),
        ("", " — summary saved to memory.\n"),
        ("class:border", rule()),
        ("", "\n"),
    ])


def _on_node_failed(event: Event) -> None:
    print_fragments([
        ("class:error", f"\n[Node Failed] {event.node_id}: "),
        ("", event.payload.get("error", "")),
        ("", "\n"),
    ])


def _on_run_completed(_event: Event) -> None:
    flush_markdown_stream()


# 注意：EventKind.CONTENT 不在此映射中。v2 LLMNode 在流式输出 TEXT_DELTA 之后
# 还会 emit CONTENT 携带完整文本作为汇总事件（见 llm_node.py），TUI 已通过
# TEXT_DELTA 渲染过，不能再次渲染，否则会重复打印。
_HANDLERS = {
    EventKind.TEXT_DELTA: _on_text_delta,
    EventKind.THINKING_DELTA: _on_thinking_delta,
    EventKind.TOOL_CALL_STARTED: _on_tool_call_started,
    EventKind.TOOL_CALL_COMPLETED: _on_tool_call_completed,
    EventKind.TOOL_DENIED: _on_tool_denied,
    EventKind.POLICY_DECIDED: _on_policy_decided,
    EventKind.NODE_STARTED: _on_node_started,
    EventKind.NODE_COMPLETED: _on_node_completed,
    EventKind.NODE_FAILED: _on_node_failed,
    EventKind.RUN_COMPLETED: _on_run_completed,
}


# ── tool approval (v2 signature) ─────────────────────────────────────────────


async def on_tool_approval_v2(invocation: ToolInvocation) -> ToolApprovalResult:
    if is_approval_auto():
        return ToolApprovalResult(approved=True)

    flush_markdown_stream()
    import json

    args_str = json.dumps(invocation.arguments, ensure_ascii=False)
    detail = format_tool_approval_detail(invocation.tool_name, args_str)
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:warn", "Tool approval required: "),
        ("class:tool", detail),
        ("", "\n"),
        ("class:border", rule()),
        ("", "\n"),
    ])
    choice = await select_prompt(
        "选择工具授权操作",
        [
            ("approve", "同意执行"),
            ("deny", "拒绝执行"),
            ("feedback", "拒绝，并给 agent 反馈"),
        ],
    )

    if choice == "approve":
        return ToolApprovalResult(approved=True)
    if choice == "feedback":
        try:
            feedback = (await read_prompt("Feedback to agent> ")).strip()
        except (EOFError, KeyboardInterrupt):
            feedback = ""
        return ToolApprovalResult(
            approved=False,
            feedback=feedback,
            continue_batch=False,
            continue_graph=True,
        )
    return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

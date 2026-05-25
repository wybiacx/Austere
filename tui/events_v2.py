"""v2 typed Event rendering for the terminal UI.

Renders core_v2.runtime.Event by EventKind. v1 三参数 on_event_styled 在
tui/events.py 中保持不变；本文件仅服务 core_v2 ReAct graph 入口。
"""

from __future__ import annotations

import difflib

from core_v2.runtime.event import Event, EventKind
from core_v2.tools.approval import ToolApprovalResult
from core_v2.tools.invocation import ToolInvocation

from tui.events import format_tool_approval_detail, format_tool_result_preview
from tui.markdown import (
    clip_display_text,
    flush_markdown_stream,
    format_tool_call,
    preview_tool_value,
    print_fragments,
    render_markdown_delta,
    reset_markdown_stream,
    rule,
    term_width,
)
from tui.prompt import read_prompt, select_prompt
from tui.style import is_approval_auto


_DELTA_KINDS = (EventKind.TEXT_DELTA, EventKind.THINKING_DELTA)
_WRITE_FILE_PREVIEW_LINES = 20
_UPDATE_FILE_ERROR_LINES = 24
_QUIET_RESULT_TOOLS = {"read_file", "list_directory", "grep", "file_info"}


def on_event_v2(event: Event) -> None:
    if event.kind == EventKind.THINKING_DELTA:
        _on_thinking_delta(event)
        return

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
    # Thinking deltas are intentionally hidden. ActivityCursor switches to a
    # transient "Thinking" indicator when these events arrive.
    return


def _format_tool_call_payload(payload: dict) -> str:
    name = payload.get("name", "")
    arguments = payload.get("arguments", {})
    if isinstance(arguments, dict):
        import json

        arguments = json.dumps(arguments, ensure_ascii=False)
    return format_tool_call(f"{name}({arguments})")


def _tool_name(payload: dict) -> str:
    name = payload.get("name", "")
    return str(name) if name else "tool"


def _tool_arguments(payload: dict) -> dict:
    arguments = payload.get("arguments", {})
    return arguments if isinstance(arguments, dict) else {}


def _meta_parts(*parts: object) -> str:
    return "  ".join(str(part) for part in parts if part not in ("", None))


def _path_meta(arguments: dict) -> str:
    path = arguments.get("path", ".")
    return str(path)


def _call_display(payload: dict) -> tuple[str, str, str]:
    name = _tool_name(payload)
    arguments = _tool_arguments(payload)
    if name == "read_file":
        line_range = ""
        if "offset" in arguments or "limit" in arguments:
            line_range = f"offset={arguments.get('offset', 0)} limit={arguments.get('limit', -1)}"
        return "Reading file", _meta_parts(_path_meta(arguments), line_range), ""
    if name == "list_directory":
        recursive = "recursive" if arguments.get("recursive") else ""
        return "Listing directory", _meta_parts(_path_meta(arguments), recursive), ""
    if name == "grep":
        return "Searching files", _meta_parts(
            f"pattern={preview_tool_value(arguments.get('pattern', ''))}",
            f"path={arguments.get('path', '.')}",
        ), ""
    if name == "file_info":
        return "Inspecting path", _path_meta(arguments), ""
    if name == "write_file":
        return "Writing file", _path_meta(arguments), ""
    if name == "update_file":
        return "Updating file", _path_meta(arguments), ""
    if name in ("bash", "run_bash"):
        return "Running command", "", str(arguments.get("command", ""))
    if name == "run_python":
        return "Running Python", "", str(arguments.get("code", ""))
    if name in ("calculate", "calculator"):
        return "Calculating", str(arguments.get("expression", "")), ""
    return f"Using {name}", "", _format_tool_call_payload(payload)


def _result_title(name: str, status: str, exit_code: int | None) -> tuple[str, str]:
    if status == "denied":
        return "Action denied", "class:warn"
    if status not in ("", "ok"):
        return f"{_friendly_tool_name(name)} failed", "class:warn"
    if name in ("bash", "run_bash"):
        if exit_code is not None:
            return f"Command output [exit {exit_code}]", "class:ok" if exit_code == 0 else "class:warn"
        return "Command output", "class:event"
    if name == "run_python":
        return "Python output", "class:event"
    if name in ("calculate", "calculator"):
        return "Calculation", "class:event"
    if name == "write_file":
        return "File written", "class:event"
    if name == "update_file":
        return "File updated", "class:event"
    return f"{_friendly_tool_name(name)} completed", "class:event"


def _friendly_tool_name(name: str) -> str:
    return name.replace("_", " ").strip().capitalize() or "Action"


def _tool_box_fragments(
    title: str,
    *,
    title_style: str = "class:tool.name",
    meta: str = "",
    body: str = "",
    body_style: str = "class:tool.result",
) -> list[tuple[str, str]]:
    width = term_width()
    title_text = f" {title} "
    left = "╭─"
    right = "─" * max(0, width - len(title_text) - len(left))
    fragments: list[tuple[str, str]] = [
        ("class:tool.box", left),
        (title_style, title_text),
        ("class:tool.box", right),
        ("", "\n"),
    ]
    if meta:
        fragments.extend([
            ("class:tool.box", "│ "),
            ("class:tool.meta", meta),
            ("", "\n"),
        ])
    if body:
        for line in body.splitlines() or [""]:
            fragments.extend([
                ("class:tool.box", "│ "),
                (body_style, line),
                ("", "\n"),
            ])
    fragments.extend([
        ("class:tool.box", "╰" + "─" * max(1, width - 1)),
        ("", "\n"),
    ])
    return fragments


def _on_tool_call_started(event: Event) -> None:
    title, meta, body = _call_display(event.payload)
    print_fragments(_tool_box_fragments(title, title_style="class:tool.name", meta=meta, body=body))
    _render_write_file_content(event.payload)


def _render_write_file_content(payload: dict) -> None:
    if payload.get("name") != "write_file":
        return
    arguments = payload.get("arguments", {})
    if not isinstance(arguments, dict):
        return
    content = arguments.get("content")
    if not isinstance(content, str):
        return

    path = arguments.get("path")
    path_label = f" for {path}" if isinstance(path, str) and path else ""
    lines = content.splitlines() or [""]
    preview_lines = lines[:_WRITE_FILE_PREVIEW_LINES]
    width = max(24, term_width() - 24)

    fragments = [
        ("class:muted", f"write_file content{path_label} ({len(content)} chars):"),
        ("", "\n"),
    ]
    for line in preview_lines:
        fragments.extend([
            ("class:markdown.code.border", "│ "),
            ("class:markdown.code", clip_display_text(line, width)),
            ("", "\n"),
        ])
    omitted = len(lines) - len(preview_lines)
    if omitted > 0:
        fragments.extend([
            ("class:muted", f"... ({omitted} more lines)"),
            ("", "\n"),
        ])
    print_fragments(fragments)


def _render_update_file_preview(payload: dict) -> None:
    if payload.get("name") != "update_file":
        return
    arguments = payload.get("arguments", {})
    if not isinstance(arguments, dict):
        return

    missing = [
        key
        for key in ("path", "old_text", "new_text")
        if not isinstance(arguments.get(key), str) or arguments.get(key) == ""
    ]
    if missing:
        _render_update_file_invalid_args(arguments, missing)
        return

    old_text = arguments.get("old_text")
    new_text = arguments.get("new_text")

    path = arguments.get("path")
    expected = arguments.get("expected_replacements", 1)
    path_label = f" for {path}" if isinstance(path, str) and path else ""
    header = f"update_file replacement{path_label} (expected replacements: {expected})"
    diff_context = max(len(old_text.splitlines()), len(new_text.splitlines()))
    diff_lines = list(difflib.unified_diff(
        old_text.splitlines(),
        new_text.splitlines(),
        fromfile="old_text",
        tofile="new_text",
        lineterm="",
        n=diff_context,
    ))
    _print_diff_block(header, diff_lines)


def _render_update_file_invalid_args(arguments: dict, missing: list[str]) -> None:
    fragments = [
        ("class:warn", f"update_file invalid arguments: missing {', '.join(missing)}"),
        ("", "\n"),
    ]
    width = max(24, term_width() - 24)
    for key in ("path", "old_text", "new_text"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            preview = value.replace("\n", "\\n")
            fragments.extend([
                ("class:muted", f"{key}: "),
                ("", clip_display_text(preview, width)),
                ("", "\n"),
            ])
    print_fragments(fragments)


def _split_unified_diff(text: str) -> tuple[str, list[str]] | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("--- ") and index + 1 < len(lines) and lines[index + 1].startswith("+++ "):
            return "\n".join(lines[:index]).strip(), lines[index:]
    return None


def _diff_line_style(line: str) -> str:
    if line.startswith(("--- ", "+++ ")):
        return "class:diff.header"
    if line.startswith("@@"):
        return "class:diff.hunk"
    if line.startswith("+"):
        return "class:diff.add"
    if line.startswith("-"):
        return "class:diff.remove"
    return "class:diff.context"


def _print_diff_block(header: str, diff_lines: list[str]) -> None:
    fragments = [
        ("class:muted", header),
        ("", "\n"),
    ]
    if not diff_lines:
        fragments.extend([
            ("class:muted", "(no textual diff)"),
            ("", "\n"),
        ])
        print_fragments(fragments)
        return

    for line in diff_lines:
        fragments.extend([
            ("class:markdown.code.border", "│ "),
            (_diff_line_style(line), line),
            ("", "\n"),
        ])
    print_fragments(fragments)


def _on_tool_call_completed(event: Event) -> None:
    payload = event.payload
    name = _tool_name(payload)
    status = payload.get("status", "")
    text = payload.get("text", "")
    if name == "update_file":
        rendered = _render_update_file_result(payload)
        if rendered:
            return
        if status != "ok":
            _render_update_file_error(payload)
            return

    if name in _QUIET_RESULT_TOOLS and status == "ok":
        return

    preview = format_tool_result_preview(text)
    title, title_style = _result_title(name, str(status), preview.exit_code)

    print_fragments(_tool_box_fragments(
        title,
        title_style=title_style,
        meta=name,
        body=preview.text,
    ))


def _render_update_file_result(payload: dict) -> bool:
    text = payload.get("text", "")
    if not isinstance(text, str):
        return False
    split = _split_unified_diff(text)
    if split is None:
        return False

    status = payload.get("status", "")
    summary, _diff_lines = split
    title, title_style = _result_title("update_file", str(status), None)
    print_fragments(_tool_box_fragments(
        title,
        title_style=title_style,
        meta="update_file",
        body=summary or "update_file completed",
    ))
    return True


def _render_update_file_error(payload: dict) -> None:
    text = payload.get("text", "")
    lines = str(text).splitlines() or [str(text)]
    preview_lines = lines[:_UPDATE_FILE_ERROR_LINES]
    width = max(80, term_width())
    rendered = "\n".join(clip_display_text(line, width) for line in preview_lines)
    omitted = len(lines) - len(preview_lines)
    if omitted > 0:
        rendered += f"\n... ({omitted} more lines)"
    print_fragments(_tool_box_fragments(
        "Update failed",
        title_style="class:warn",
        meta="update_file",
        body=rendered,
    ))


def _on_tool_denied(event: Event) -> None:
    payload = event.payload
    name = _tool_name(payload)
    text = payload.get("text", "")
    print_fragments(_tool_box_fragments(
        "Action denied",
        title_style="class:warn",
        meta=name,
        body=str(text),
    ))


def _on_policy_decided(event: Event) -> None:
    decision = event.payload.get("decision", "")
    if decision == "allow":
        return
    name = str(event.payload.get("name", "tool"))
    reason = event.payload.get("reason", "") or event.payload.get("rule", "")
    if decision == "require_approval":
        title = "Review required"
        title_style = "class:warn"
    elif decision == "deny":
        title = "Policy denied"
        title_style = "class:error"
    else:
        title = f"Policy: {decision}"
        title_style = "class:warn"
    print_fragments(_tool_box_fragments(
        title,
        title_style=title_style,
        meta=name,
        body=str(reason) if reason else "",
        body_style="class:tool.meta",
    ))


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
        ("class:warn", "Review action: "),
        ("class:tool", detail),
        ("", "\n"),
    ])
    _render_update_file_preview({
        "name": invocation.tool_name,
        "arguments": invocation.arguments,
    })
    print_fragments([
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

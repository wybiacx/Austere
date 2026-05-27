"""Agent event callbacks rendered for the terminal UI."""

import json
import re
from dataclasses import dataclass

from core.tools.approval import ToolApprovalResult
from tui.markdown import (
    clip_display_text,
    flush_markdown_stream,
    format_tool_call,
    print_fragments,
    render_markdown_delta,
    reset_markdown_stream,
    rule,
    term_width,
)
from tui.prompt import read_prompt, select_prompt
from tui.style import is_approval_auto

_TOOL_RESULT_PREVIEW_LINES = 8
_EXIT_CODE_RE = re.compile(r"^\[exit code: (-?\d+)\]\s*$")


@dataclass(frozen=True)
class ToolResultPreview:
    text: str
    exit_code: int | None = None


def format_tool_result_preview(
    detail: str,
    max_lines: int = _TOOL_RESULT_PREVIEW_LINES,
) -> ToolResultPreview:
    lines = detail.splitlines() or [detail]
    exit_code = None
    if lines:
        match = _EXIT_CODE_RE.match(lines[-1])
        if match:
            exit_code = int(match.group(1))
            lines = lines[:-1] or [""]

    preview = lines[:max_lines]
    width = max(24, term_width() - 24)
    rendered = "\n".join(clip_display_text(line, width) for line in preview)
    omitted = len(lines) - len(preview)
    if omitted > 0:
        rendered += f"\n... ({omitted} more lines)"
    return ToolResultPreview(text=rendered, exit_code=exit_code)


def format_tool_approval_detail(name: str, args: str) -> str:
    if name not in ("run_bash", "bash"):
        return format_tool_call(f"{name}({args})")

    try:
        parsed = json.loads(args)
    except json.JSONDecodeError:
        return format_tool_call(f"{name}({args})")

    if not isinstance(parsed, dict) or "command" not in parsed:
        return format_tool_call(f"{name}({args})")

    command = str(parsed["command"])
    timeout = parsed.get("timeout")
    timeout_label = f" timeout={timeout}" if timeout is not None else ""
    return f"{name} command{timeout_label}:\n{command}"


def on_event_styled(phase: str, event_type: str, detail: str):
    if event_type == "ReasoningDelta":
        return

    last_ev = getattr(on_event_styled, "_last_event", None)
    is_delta = event_type in ("TextDelta", "ReasoningDelta")
    was_delta = last_ev in ("TextDelta", "ReasoningDelta")

    if last_ev == "TextDelta" and event_type != "TextDelta":
        flush_markdown_stream()
    if (was_delta and not is_delta) or (was_delta and is_delta and event_type != last_ev):
        print()
    on_event_styled._last_event = event_type

    if event_type == "TextDelta":
        render_markdown_delta(detail)
    elif event_type == "Clarify":
        print_fragments(
            [
                ("class:border", "\n" + rule()),
                ("", "\n"),
                ("class:phase", f"[{phase}] "),
                ("class:event", f"{event_type}: "),
                ("", detail),
                ("", "\n"),
                ("class:border", rule()),
            ]
        )
    elif event_type == "ClarifyAnswer":
        pass
    elif event_type in ("Plan", "Done", "Summary"):
        print_fragments(
            [
                ("", "\n"),
                ("class:phase", f"[{phase}] "),
                ("class:event", f"{event_type}: "),
                ("", detail),
            ]
        )
    elif event_type == "Content":
        from tui.markdown import print_markdown

        print_fragments(
            [
                ("", "\n"),
                ("class:phase", f"[{phase}] "),
                ("class:event", "Content:"),
                ("", "\n"),
            ]
        )
        print_markdown(detail)
    elif event_type == "Tool Result":
        preview = format_tool_result_preview(detail)
        if preview.exit_code is None:
            label = "Tool Result: "
            label_style = "class:event"
        else:
            label = f"Tool Result [exit {preview.exit_code}]: "
            label_style = "class:ok" if preview.exit_code == 0 else "class:warn"
        print_fragments(
            [
                ("class:phase", f"[{phase}] "),
                (label_style, label),
                ("", "\n"),
                ("", preview.text),
                ("", "\n"),
            ]
        )
    else:
        event_style = "class:tool" if event_type in ("Tool Call", "Tool Denied") else "class:event"
        display_detail = format_tool_call(detail) if event_type in ("Tool Call", "Tool Denied") else detail
        print_fragments(
            [
                ("class:phase", f"[{phase}] "),
                (event_style, f"{event_type}: "),
                ("", display_detail),
                ("", "\n"),
            ]
        )


async def on_clarity(question: str) -> str:
    print_fragments(
        [
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:warn", "Planner 需要澄清: "),
            ("", question),
            ("", "\n"),
            ("class:border", rule()),
        ]
    )
    try:
        return (await read_prompt("Your answer> ")).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


async def on_tool_approval(name: str, args: str) -> ToolApprovalResult:
    if is_approval_auto():
        return ToolApprovalResult(approved=True)

    flush_markdown_stream()
    detail = format_tool_approval_detail(name, args)
    print_fragments(
        [
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:warn", "Tool approval required: "),
            ("class:tool", detail),
            ("", "\n"),
            ("class:border", rule()),
            ("", "\n"),
        ]
    )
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
        return ToolApprovalResult(approved=False, feedback=feedback)
    return ToolApprovalResult(approved=False)


def reset_event_stream() -> None:
    reset_markdown_stream()
    if hasattr(on_event_styled, "_last_event"):
        delattr(on_event_styled, "_last_event")

"""Agent event callbacks rendered for the terminal UI."""

from tui.markdown import (
    flush_markdown_stream,
    format_tool_call,
    print_fragments,
    render_markdown_delta,
    reset_markdown_stream,
    rule,
)
from tui.prompt import read_prompt
from tui.style import RESET_STYLE, THINKING_STYLE


def on_event_styled(phase: str, event_type: str, detail: str):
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
    elif event_type == "ReasoningDelta":
        print(f"{THINKING_STYLE}{detail}{RESET_STYLE}", end="", flush=True)
    elif event_type == "Clarify":
        print_fragments([
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:phase", f"[{phase}] "),
            ("class:event", f"{event_type}: "),
            ("", detail),
            ("", "\n"),
            ("class:border", rule()),
        ])
    elif event_type == "ClarifyAnswer":
        pass
    elif event_type in ("Plan", "Done", "Summary"):
        print_fragments([
            ("", "\n"),
            ("class:phase", f"[{phase}] "),
            ("class:event", f"{event_type}: "),
            ("", detail),
        ])
    elif event_type == "Content":
        from tui.markdown import print_markdown

        print_fragments([
            ("", "\n"),
            ("class:phase", f"[{phase}] "),
            ("class:event", "Content:"),
            ("", "\n"),
        ])
        print_markdown(detail)
    else:
        event_style = "class:tool" if event_type == "Tool Call" else "class:event"
        display_detail = format_tool_call(detail) if event_type == "Tool Call" else detail
        print_fragments([
            ("class:phase", f"[{phase}] "),
            (event_style, f"{event_type}: "),
            ("", display_detail),
            ("", "\n"),
        ])


async def on_clarity(question: str) -> str:
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:warn", "Planner 需要澄清: "),
        ("", question),
        ("", "\n"),
        ("class:border", rule()),
    ])
    try:
        return (await read_prompt("Your answer> ")).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def reset_event_stream() -> None:
    reset_markdown_stream()
    if hasattr(on_event_styled, "_last_event"):
        delattr(on_event_styled, "_last_event")


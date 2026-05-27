"""Slash command handling for the interactive REPL."""

from app.runtime import AgentRuntime
from app.state import ReplState
from tui.markdown import print_fragments
from tui.renderer import print_help, print_react_messages


async def handle_command(user_input: str, state: ReplState, runtime: AgentRuntime) -> str:
    """Handle a slash command.

    Returns one of: "handled", "exit", or "unknown".
    """
    cmd = user_input.lower().split()[0]

    if cmd in ("/exit", "/quit"):
        print_fragments([("class:ok", "Goodbye!")])
        return "exit"

    if cmd == "/help":
        print_help()
        return "handled"

    return _handle_react_command(cmd, state, runtime)


def _handle_react_command(cmd: str, state: ReplState, runtime: AgentRuntime) -> str:
    agent = runtime.get_agent("react")
    if cmd == "/messages":
        print_react_messages(agent.memory)
        return "handled"
    if cmd == "/clear":
        agent.memory.messages = [agent.memory.messages[0]]
        agent.memory.current_tokens = 0
        print_fragments([("class:ok", "Conversation cleared.\n")])
        return "handled"
    if cmd == "/stats":
        mem = agent.memory
        print_fragments(
            [
                ("class:title", "Stats  "),
                ("", f"Messages: {len(mem.messages)}  |  "),
                ("", f"Tokens: {mem.current_tokens:,} / {mem.max_tokens:,}  "),
                ("class:muted", f"({mem.get_usage_percent():.1f}%)\n"),
            ]
        )
        return "handled"
    return "unknown"


def print_unknown_command(cmd: str) -> None:
    print_fragments(
        [
            ("class:error", f"Unknown command: {cmd}. "),
            ("", "Type "),
            ("class:cmd", "/help"),
            ("", " for available commands.\n"),
        ]
    )

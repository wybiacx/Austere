"""Slash command handling for the interactive REPL."""

from app.runtime import AgentRuntime
from app.state import ReplState
from tui.markdown import print_fragments
from tui.renderer import print_banner, print_help, print_memory, print_react_messages
from tui.style import set_ui_status

AGENT_TITLES = {
    "react": "AustereReAct",
    "plan": "AusterePlanSolve",
    "reflect": "AustereReflection",
}


async def handle_command(user_input: str, state: ReplState, runtime: AgentRuntime) -> str:
    """Handle a slash command.

    Returns one of: "handled", "exit", or "unknown".
    """
    parts = user_input.lower().split()
    cmd = parts[0]

    if cmd in ("/exit", "/quit"):
        print_fragments([("class:ok", "Goodbye!")])
        return "exit"

    if cmd == "/mode":
        return _handle_mode(parts, state)

    if cmd == "/help":
        print_help(state.current_mode, state.max_clarify, state.max_exec, state.reflection_rounds)
        return "handled"

    if state.current_mode == "react":
        return _handle_react_command(cmd, state, runtime)
    if state.current_mode == "plan":
        return _handle_plan_command(cmd, state, runtime, parts)
    if state.current_mode == "reflect":
        return _handle_reflect_command(cmd, state, runtime, parts)

    return "unknown"


def _handle_mode(parts: list[str], state: ReplState) -> str:
    if len(parts) < 2 or parts[1] not in ("react", "plan", "reflect"):
        print_fragments([
            ("class:warn", "Usage: "),
            ("class:cmd", "/mode <react|plan|reflect> "),
            ("", f"(current: {state.current_mode})\n"),
        ])
        return "handled"

    new_mode = parts[1]
    if new_mode != state.current_mode:
        state.current_mode = new_mode
        set_ui_status(mode=state.current_mode)
        print_banner(
            AGENT_TITLES[state.current_mode],
            state.provider,
            state.model_name,
            mcp=state.use_mcp,
            stream=state.stream,
        )
    else:
        print_fragments([("class:muted", f"Already in {state.current_mode} mode.\n")])
    return "handled"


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
        print_fragments([
            ("class:title", "Stats  "),
            ("", f"Messages: {len(mem.messages)}  |  "),
            ("", f"Tokens: {mem.current_tokens:,} / {mem.max_tokens:,}  "),
            ("class:muted", f"({mem.get_usage_percent():.1f}%)\n"),
        ])
        return "handled"
    return "unknown"


def _handle_plan_command(cmd: str, state: ReplState, runtime: AgentRuntime, parts: list[str]) -> str:
    agent = runtime.get_agent("plan")
    if cmd == "/messages":
        print_memory(agent.plan_memory, "Plan Memory")
        print_memory(agent.executor_memory, "Executor Memory")
        print_memory(agent.summary_memory, "Summary Memory")
        print()
        return "handled"
    if cmd == "/clear":
        agent.reset_memory()
        print_fragments([("class:ok", "All memories cleared.\n")])
        return "handled"
    if cmd == "/clarify":
        if len(parts) > 1:
            try:
                state.max_clarify = int(parts[1])
                print_fragments([("class:ok", f"Max clarify rounds set to {state.max_clarify}\n")])
            except ValueError:
                print_fragments([("class:error", f"Invalid number: {parts[1]}\n")])
        else:
            print_fragments([("", f"Max clarify rounds: {state.max_clarify}\n")])
        return "handled"
    if cmd == "/exec":
        if len(parts) > 1:
            try:
                state.max_exec = int(parts[1])
                print_fragments([("class:ok", f"Max executor iterations set to {state.max_exec}\n")])
            except ValueError:
                print_fragments([("class:error", f"Invalid number: {parts[1]}\n")])
        else:
            print_fragments([("", f"Max executor iterations: {state.max_exec}\n")])
        return "handled"
    return "unknown"


def _handle_reflect_command(cmd: str, state: ReplState, runtime: AgentRuntime, parts: list[str]) -> str:
    agent = runtime.get_agent("reflect")
    if cmd == "/messages":
        print_memory(agent.generate_memory, "Generate Memory")
        print_memory(agent.critic_memory, "Critic Memory")
        print_memory(agent.improve_memory, "Improver Memory")
        print()
        return "handled"
    if cmd == "/clear":
        agent.reset_memory()
        print_fragments([("class:ok", "All memories cleared.\n")])
        return "handled"
    if cmd == "/rounds":
        if len(parts) > 1:
            try:
                state.reflection_rounds = int(parts[1])
                print_fragments([("class:ok", f"Reflection rounds set to {state.reflection_rounds}\n")])
            except ValueError:
                print_fragments([("class:error", f"Invalid number: {parts[1]}\n")])
        else:
            print_fragments([("", f"Reflection rounds: {state.reflection_rounds}\n")])
        return "handled"
    return "unknown"


def print_unknown_command(cmd: str) -> None:
    print_fragments([
        ("class:error", f"Unknown command: {cmd}. "),
        ("", "Type "),
        ("class:cmd", "/help"),
        ("", " for available commands.\n"),
    ])


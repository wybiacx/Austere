"""Interactive REPL for core_v2 ReAct (M4).

完全用 v2 own TUI（tui/v2/*），不依赖 v1 的 tui 模块。
"""

from __future__ import annotations

from app.config import resolve_config, resolve_model_name
from app.runners_v2 import run_react_v2
from app.runtime_v2 import AgentRuntimeV2
from tui.v2.approval import on_tool_approval_v2
from tui.v2.prompt import read_prompt_v2
from tui.v2.renderer import (
    print_banner,
    print_blank,
    print_error,
    print_help,
    print_info,
    print_messages,
    print_stats,
    print_summary,
    print_tools,
)
from tui.v2.state import (
    is_approval_auto_v2,
    set_ui_status_v2,
    toggle_approval_auto_v2,
)


async def repl_v2(
    provider: str,
    model: str | None,
    use_mcp: bool = False,
    mcp_mode: str = "sandbox",
    mcp_workspace: list[str] | None = None,
    token_budget: int = 800000,
    compact_threshold: float = 0.8,
    max_steps: int = 30,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
) -> None:
    model_name = resolve_model_name(provider, model)
    llm_config = resolve_config(provider, model_name)
    set_ui_status_v2(
        mode="react-v2",
        provider=provider,
        model=model_name,
        mcp=use_mcp,
    )

    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        use_mcp=use_mcp,
        mcp_mode=mcp_mode,
        mcp_workspace=mcp_workspace,
        max_steps=max_steps,
        token_budget=token_budget,
        compact_threshold=compact_threshold,
        minimal_env=minimal_env,
        env_allow=env_allow or [],
    )
    await runtime.start(approval_callback=on_tool_approval_v2)

    agent_label = "react"
    print_banner(agent_label, provider, model_name, mcp=use_mcp)

    try:
        while True:
            try:
                user_input = (await read_prompt_v2()).strip()
            except (EOFError, KeyboardInterrupt):
                print_info("goodbye.")
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                if _handle_command(user_input, runtime) == "exit":
                    break
                continue

            print_blank()
            try:
                await run_react_v2(runtime, user_input)
            except Exception as exc:
                print_error(str(exc))
    finally:
        await runtime.close()


def _handle_command(user_input: str, runtime: AgentRuntimeV2) -> str | None:
    cmd = user_input.lower().split()[0]
    if cmd in ("/exit", "/quit"):
        print_info("goodbye.")
        return "exit"
    if cmd == "/help":
        print_help()
        return None
    if cmd == "/messages":
        print_messages(runtime.memory)
        return None
    if cmd == "/clear":
        runtime.clear_memory()
        print_info("conversation cleared.")
        print_blank()
        return None
    if cmd == "/stats":
        print_stats(runtime)
        return None
    if cmd == "/compact":
        runtime.force_compact = True
        print_info("will compact conversation on next turn.")
        print_blank()
        return None
    if cmd == "/summary":
        print_summary(runtime.memory)
        return None
    if cmd == "/approval":
        toggle_approval_auto_v2()
        mode = "auto" if is_approval_auto_v2() else "manual"
        print_info(f"approval mode: {mode}")
        print_blank()
        return None
    if cmd == "/tools":
        print_tools(runtime)
        return None
    print_error(f"unknown command: {cmd}. type /help for available commands.")
    return None

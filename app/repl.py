"""Interactive REPL loop."""

from app.commands import print_unknown_command, handle_command
from app.config import resolve_config, resolve_model_name
from app.runners import run_plan, run_react, run_reflection
from app.runtime import AgentRuntime
from app.state import ReplState
from tui.markdown import print_fragments
from tui.prompt import read_prompt
from tui.renderer import print_banner
from tui.style import set_ui_status


async def repl(
    provider: str,
    model: str | None,
    stream: bool = False,
    use_mcp: bool = False,
    mcp_mode: str = "sandbox",
    mcp_workspace: list[str] | None = None,
):
    model_name = resolve_model_name(provider, model)
    llm_config = resolve_config(provider, model_name)
    state = ReplState(
        provider=provider,
        model_name=model_name,
        stream=stream,
        use_mcp=use_mcp,
    )
    set_ui_status(
        mode=state.current_mode,
        provider=provider,
        model=model_name,
        stream=stream,
        mcp=use_mcp,
    )

    runtime = AgentRuntime(
        llm_config=llm_config,
        use_mcp=use_mcp,
        mcp_mode=mcp_mode,
        mcp_workspace=mcp_workspace,
        max_iters=state.max_iters,
    )
    await runtime.start()

    print_banner("AustereReAct", provider, model_name, mcp=use_mcp, stream=stream)

    try:
        while True:
            prompt_map = {"react": "You> ", "plan": "Task> ", "reflect": "Task> "}

            try:
                user_input = (await read_prompt(prompt_map.get(state.current_mode, "> "))).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                result = await handle_command(user_input, state, runtime)
                if result == "exit":
                    break
                if result == "unknown":
                    print_unknown_command(user_input.lower().split()[0])
                continue

            print()
            try:
                if state.current_mode == "react":
                    await run_react(runtime.get_agent("react"), user_input, stream=stream)
                elif state.current_mode == "plan":
                    await run_plan(
                        runtime.get_agent("plan"),
                        user_input,
                        state.max_clarify,
                        state.max_exec,
                        stream=stream,
                    )
                elif state.current_mode == "reflect":
                    await run_reflection(
                        runtime.get_agent("reflect"),
                        user_input,
                        state.max_iters,
                        state.reflection_rounds,
                        stream=stream,
                    )
            except Exception as exc:
                print_fragments([("class:error", f"\n[ERROR] {exc}\n")])
            print()
    finally:
        await runtime.close()


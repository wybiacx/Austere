"""Interactive REPL for the Austere ReAct graph."""

from __future__ import annotations

from austere.app.config import resolve_config, resolve_model_name
from austere.app.runners import resume_react_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.tools.providers import load_mcp_server_configs
from austere.tui.approval import on_tool_approval_v2
from austere.tui.prompt import read_prompt_v2
from austere.tui.renderer import (
    print_banner,
    print_blank,
    print_error,
    print_help,
    print_info,
    print_messages,
    print_run_replay,
    print_runs,
    print_stats,
    print_summary,
    print_tools,
)
from austere.tui.state import (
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
    token_budget: int = 200000,
    compact_threshold: float = 0.8,
    max_steps: int = 60,
    minimal_env: bool = False,
    env_allow: list[str] | None = None,
    resume_run_id: str | None = None,
    mcp_config_path: str | None = None,
) -> None:
    if mcp_config_path and not use_mcp:
        raise ValueError("--mcp-config cannot be used with --no-mcp")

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
        autosave=True,
        mcp_server_configs=load_mcp_server_configs(mcp_config_path) if mcp_config_path else None,
    )
    await runtime.start(approval_callback=on_tool_approval_v2)

    agent_label = "react"
    print_banner(agent_label, provider, model_name, mcp=use_mcp)

    try:
        if resume_run_id:
            await _load_for_resume(runtime, resume_run_id)
        while True:
            try:
                user_input = (await read_prompt_v2()).strip()
            except (EOFError, KeyboardInterrupt):
                _print_exit_resume_hint(runtime)
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                result = await _handle_command(user_input, runtime)
                if result == "exit":
                    break
                continue

            # Incomplete runs (max_steps hit, Ctrl+C, etc.) used to require
            # the user to choose /resume or /clear explicitly. AgentRuntimeV2
            # now handles a new prompt as a redirect: unmatched tool_calls
            # become synthetic denied observations carrying the real reason,
            # so OpenAI-shaped APIs stay happy and the model sees why the
            # previous plan was cut off. Use /resume to keep going on the
            # same task instead of redirecting.
            print_blank()
            try:
                await run_react_v2(runtime, user_input)
            except Exception as exc:
                print_error(str(exc))
    finally:
        await runtime.close()


async def _handle_command(user_input: str, runtime: AgentRuntimeV2) -> str | None:
    cmd = user_input.lower().split()[0]
    parts = user_input.split()
    if cmd in ("/exit", "/quit"):
        _print_exit_resume_hint(runtime)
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
    if cmd == "/save":
        snapshot = runtime.save_run()
        print_info(f"saved run: {snapshot.run_id}")
        print_blank()
        return None
    if cmd == "/runs":
        print_runs(runtime)
        return None
    if cmd == "/resume":
        if len(parts) >= 2:
            await _load_for_resume(runtime, parts[1])
            return None
        if not runtime.can_resume():
            print_info("no loaded incomplete run to resume. Use /resume <run_id> or /resume latest.")
            print_blank()
            return None
        print_blank()
        try:
            await resume_react_v2(runtime)
        except Exception as exc:
            print_error(str(exc))
        return None
    print_error(f"unknown command: {cmd}. type /help for available commands.")
    return None


async def _load_for_resume(runtime: AgentRuntimeV2, run_id: str) -> None:
    try:
        snapshot = runtime.load_latest_run() if run_id == "latest" else runtime.load_run(run_id)
    except FileNotFoundError:
        print_error(f"saved run not found: {run_id}")
        return
    except ValueError as exc:
        print_error(str(exc))
        return
    status = "done" if snapshot.state.get("done") else "incomplete"
    node = snapshot.state.get("current_node") or "-"
    print_info(f"loaded run: {snapshot.run_id} ({status}, node={node})")
    print_run_replay(runtime.run)
    if runtime.can_resume():
        print_blank()
        try:
            await resume_react_v2(runtime)
        except Exception as exc:
            print_error(str(exc))
        return
    print_info("run is already complete; nothing to resume.")
    print_blank()


def _print_exit_resume_hint(runtime: AgentRuntimeV2) -> None:
    print_info(f"Goodbye. Current run id: {runtime.run.id}")
    print_info(f"You can resume this run with: austere --resume {runtime.run.id}")

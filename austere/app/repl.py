"""Interactive REPL for the Austere ReAct graph."""

from __future__ import annotations

from austere.app.config import resolve_config, resolve_model_name
from austere.app.frontend import Frontend
from austere.app.runners import resume_react_v2, run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.tools.policy import PolicySet
from austere.core.tools.providers import load_mcp_server_configs


async def repl_v2(
    provider: str,
    model: str | None,
    frontend: Frontend,
    *,
    policy: PolicySet | None = None,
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
    frontend.set_status(
        mode="react-v2",
        provider=provider,
        model=model_name,
        mcp=use_mcp,
    )

    runtime_kwargs: dict = dict(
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
    if policy is not None:
        runtime_kwargs["policy"] = policy
    runtime = AgentRuntimeV2(**runtime_kwargs)
    await runtime.start(approval_callback=frontend.request_tool_approval)

    agent_label = "react"
    frontend.print_banner(agent_label, provider, model_name, mcp=use_mcp)

    try:
        if resume_run_id:
            await _load_for_resume(runtime, resume_run_id, frontend)
        while True:
            try:
                user_input = (await frontend.read_prompt()).strip()
            except (EOFError, KeyboardInterrupt):
                _print_exit_resume_hint(runtime, frontend)
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                result = await _handle_command(user_input, runtime, frontend)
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
            frontend.print_blank()
            try:
                await run_react_v2(runtime, user_input, frontend)
            except Exception as exc:
                frontend.print_error(str(exc))
    finally:
        await runtime.close()


async def _handle_command(user_input: str, runtime: AgentRuntimeV2, frontend: Frontend) -> str | None:
    cmd = user_input.lower().split()[0]
    parts = user_input.split()
    if cmd in ("/exit", "/quit"):
        _print_exit_resume_hint(runtime, frontend)
        return "exit"
    if cmd == "/help":
        frontend.print_help()
        return None
    if cmd == "/messages":
        frontend.print_messages(runtime.memory)
        return None
    if cmd == "/clear":
        runtime.clear_memory()
        frontend.print_info("conversation cleared.")
        frontend.print_blank()
        return None
    if cmd == "/stats":
        frontend.print_stats(runtime)
        return None
    if cmd == "/compact":
        runtime.force_compact = True
        frontend.print_info("will compact conversation on next turn.")
        frontend.print_blank()
        return None
    if cmd == "/summary":
        frontend.print_summary(runtime.memory)
        return None
    if cmd == "/approval":
        is_auto = frontend.toggle_approval_auto()
        mode = "auto" if is_auto else "manual"
        frontend.print_info(f"approval mode: {mode}")
        frontend.print_blank()
        return None
    if cmd == "/tools":
        frontend.print_tools(runtime)
        return None
    if cmd == "/save":
        snapshot = runtime.save_run()
        frontend.print_info(f"saved run: {snapshot.run_id}")
        frontend.print_blank()
        return None
    if cmd == "/runs":
        frontend.print_runs(runtime)
        return None
    if cmd == "/resume":
        if len(parts) >= 2:
            await _load_for_resume(runtime, parts[1], frontend)
            return None
        if not runtime.can_resume():
            frontend.print_info("no loaded incomplete run to resume. Use /resume <run_id> or /resume latest.")
            frontend.print_blank()
            return None
        frontend.print_blank()
        try:
            await resume_react_v2(runtime, frontend)
        except Exception as exc:
            frontend.print_error(str(exc))
        return None
    frontend.print_error(f"unknown command: {cmd}. type /help for available commands.")
    return None


async def _load_for_resume(runtime: AgentRuntimeV2, run_id: str, frontend: Frontend) -> None:
    try:
        snapshot = runtime.load_latest_run() if run_id == "latest" else runtime.load_run(run_id)
    except FileNotFoundError:
        frontend.print_error(f"saved run not found: {run_id}")
        return
    except ValueError as exc:
        frontend.print_error(str(exc))
        return
    status = "done" if snapshot.state.get("done") else "incomplete"
    node = snapshot.state.get("current_node") or "-"
    frontend.print_info(f"loaded run: {snapshot.run_id} ({status}, node={node})")
    frontend.print_run_replay(runtime.run)
    if runtime.can_resume():
        frontend.print_blank()
        try:
            await resume_react_v2(runtime, frontend)
        except Exception as exc:
            frontend.print_error(str(exc))
        return
    frontend.print_info("run is already complete; nothing to resume.")
    frontend.print_blank()


def _print_exit_resume_hint(runtime: AgentRuntimeV2, frontend: Frontend) -> None:
    frontend.print_info(f"Goodbye. Current run id: {runtime.run.id}")
    frontend.print_info(f"You can resume this run with: austere --resume {runtime.run.id}")

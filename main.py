#!/usr/bin/env python3
"""Agentic Learn — 统一交互式 REPL，支持在 AustereReAct / AusterePlanSolve / AustereReflection 之间切换。

Usage:
  python main.py
  python main.py --provider openrouter
  python main.py --stream
  python main.py --mcp --mcp-mode host --mcp-workspace /home/user/projects
"""

import argparse
import asyncio
import logging
import os
import sys

from prompt_toolkit import PromptSession

from core.agent.austere_react import AustereReAct
from core.agent.austere_plan_solve import AusterePlanSolve
from core.agent.austere_reflection import AustereReflection
from core.tools import create_default_registry
from core.tools.base import ToolRegistry
from core.mcp.client import MCPToolManager
from core.mcp.config import create_default_configs, build_manager
from core.logger import setup_logging

setup_logging(level=logging.WARNING)

# ── shared config ──────────────────────────────────────────────────────────────────

DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
    "local": "Qwen3.6-27B",
}

ROLE_PROMPT = (
    "You are a helpful assistant with access to tools. "
    "Use the calculator for math, run_python for data analysis, "
    "and get_current_time when you need the current date/time. "
    "Always use tools when appropriate rather than guessing."
)

# ── styling ───────────────────────────────────────────────────────────────────────

_THINKING = "\033[2m\033[48;5;235m"
_TOOL_CALL = "\033[33m"
_TOOL_RESULT = "\033[36m"
_PHASE = "\033[1;35m"
_RESET = "\033[0m"

_EVENT_STYLE = {
    "Thinking": _THINKING,
    "Tool Call": _TOOL_CALL,
    "Tool Result": _TOOL_RESULT,
}

_prompt_session: PromptSession | None = None


async def _read_prompt(prompt_text: str) -> str:
    """Read one interactive line with better wide-character editing support."""
    global _prompt_session
    if sys.stdin.isatty():
        if _prompt_session is None:
            _prompt_session = PromptSession()
        return await _prompt_session.prompt_async(prompt_text)
    return await asyncio.to_thread(input, prompt_text)


def _on_event_styled(phase: str, event_type: str, detail: str):
    last_ev = getattr(_on_event_styled, "_last_event", None)
    is_delta = event_type in ("TextDelta", "ReasoningDelta")
    was_delta = last_ev in ("TextDelta", "ReasoningDelta")
    if (was_delta and not is_delta) or (was_delta and is_delta and event_type != last_ev):
        print()
    _on_event_styled._last_event = event_type

    style = _EVENT_STYLE.get(event_type, "")
    reset = _RESET if style else ""
    if event_type == "TextDelta":
        print(detail, end="", flush=True)
    elif event_type == "ReasoningDelta":
        print(f"{_THINKING}{detail}{_RESET}", end="", flush=True)
    elif event_type == "Clarify":
        print(f"\n{'─' * 50}")
        print(f"{style}[{phase}][{event_type}] {detail}{reset}")
        print(f"{'─' * 50}")
    elif event_type == "ClarifyAnswer":
        pass
    elif event_type in ("Plan", "Done", "Summary"):
        print(f"\n{_PHASE}[{phase}] {event_type}: {detail}{_RESET}")
    elif event_type == "Content":
        print(f"\n{_PHASE}[{phase}] Content:{_RESET}\n{detail}")
    else:
        print(f"{style}[{phase}][{event_type}] {detail}{reset}")


async def _on_clarity(question: str) -> str:
    print(f"\n{'─' * 50}")
    print(f"[Planner 需要澄清] {question}")
    print(f"{'─' * 50}")
    try:
        return (await _read_prompt("Your answer> ")).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


# ── config ────────────────────────────────────────────────────────────────────────


def _resolve_config(provider: str, model: str | None) -> dict:
    provider = provider.lower()
    model_name = model or DEFAULT_MODELS[provider]

    if provider == "deepseek":
        api_key = os.getenv("DEEPSEEK_API_KEY")
    elif provider == "openrouter":
        api_key = os.getenv("OPENROUTER_API_KEY")
    elif provider == "local":
        api_key = "not-needed"
    else:
        print(f"[FATAL] Unknown provider: {provider}")
        sys.exit(1)

    if not api_key:
        print(f"[FATAL] {provider.upper()}_API_KEY not found in environment")
        sys.exit(1)

    llm_config: dict = {
        "provider": provider,
        "model_name": model_name,
        "api_key": api_key,
        "temperature": 0.3,
    }
    if provider == "openrouter":
        llm_config["base_url"] = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        llm_config["extra_body"] = {"reasoning": {"enabled": True}}
    elif provider == "deepseek":
        llm_config["base_url"] = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")

    return llm_config


# ── builders ──────────────────────────────────────────────────────────────────────


def _build_react(llm_config: dict, tools: ToolRegistry | MCPToolManager, max_iters: int) -> AustereReAct:
    return AustereReAct(
        name="austere-react",
        role_prompt=ROLE_PROMPT,
        tools=tools,
        llm_config=llm_config,
        max_iterations=max_iters,
    )


def _build_plan(llm_config: dict, tools: ToolRegistry | MCPToolManager) -> AusterePlanSolve:
    return AusterePlanSolve(
        name="austere-plan-solve",
        tools=tools,
        llm_config=llm_config,
    )


def _build_reflection(llm_config: dict, tools: ToolRegistry | MCPToolManager) -> AustereReflection:
    return AustereReflection(
        name="austere-reflection",
        tools=tools,
        llm_config=llm_config,
    )


# ── message printing ──────────────────────────────────────────────────────────────


def _print_memory(memory, title: str):
    print(f"\n--- {title} ---")
    for i, m in enumerate(memory.messages):
        role = m["role"]
        content = m.get("content", "")
        if role == "tool":
            print(f"  [{i}] tool (id={m.get('tool_call_id')}): {content[:150]}")
        elif role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            print(f"  [{i}] assistant -> tool_calls: {names}")
        elif role == "assistant":
            print(f"  [{i}] assistant: {content[:250]}")
        elif role == "user":
            print(f"  [{i}] user: {content[:250]}")
        elif role == "system":
            print(f"  [{i}] system: {content[:150]}")


# ── mode handlers ─────────────────────────────────────────────────────────────────


async def run_react(agent: AustereReAct, user_input: str, stream: bool = False):
    if stream:
        await agent.run_stream(user_input, on_event=_on_event_styled)
    else:
        await agent.run(user_input, on_event=_on_event_styled)
    print()


async def run_plan(agent: AusterePlanSolve, user_input: str, max_clarify: int, max_exec: int, stream: bool = False):
    if stream:
        result = await agent.run_stream(
            user_input,
            on_clarity=_on_clarity,
            on_event=_on_event_styled,
            max_clarify_rounds=max_clarify,
            max_executor_iterations=max_exec,
        )
    else:
        result = await agent.run(
            user_input,
            on_clarity=_on_clarity,
            on_event=_on_event_styled,
            max_clarify_rounds=max_clarify,
            max_executor_iterations=max_exec,
        )
    print(f"\n{_PHASE}── Result ──{_RESET}")
    print(result)
    print()


async def run_reflection(agent: AustereReflection, user_input: str, max_iters: int, rounds: int, stream: bool = False):
    if stream:
        result = await agent.run_stream(
            user_input,
            on_event=_on_event_styled,
            max_iterations=max_iters,
            reflection_rounds=rounds,
        )
    else:
        result = await agent.run(
            user_input,
            on_event=_on_event_styled,
            max_iterations=max_iters,
            reflection_rounds=rounds,
        )
    print(f"\n{_PHASE}── Result ──{_RESET}")
    print(result)
    print()


# ── REPL ──────────────────────────────────────────────────────────────────────────


def _print_banner(agent_type: str, provider: str, model: str, mcp: bool = False, stream: bool = False):
    stream_info = " [stream]" if stream else ""
    mcp_info = " [MCP]" if mcp else ""
    print(f"\n{'=' * 50}")
    print(f"  Agentic Learn — {agent_type}{mcp_info}{stream_info}")
    print(f"  Provider: {provider}    Model: {model}")
    print(f"  Type /help for commands, /exit to quit")
    print(f"{'=' * 50}\n")


def _print_help(current_mode: str):
    print()
    print("Commands:")
    print("  /mode <react|plan|reflect>  切换 Agent 模式")
    print("  /exit, /quit                退出")
    print()
    if current_mode == "react":
        print("  /messages    打印对话历史")
        print("  /clear       清空对话历史")
        print("  /stats       打印 token 统计")
    elif current_mode == "plan":
        print("  /messages    打印 Plan / Executor / Summary 三个 memory")
        print("  /clear       清空所有 memory")
        print("  /clarify N   设置最大澄清轮数 (当前: variable)")
        print("  /exec N      设置最大执行迭代数 (当前: variable)")
    elif current_mode == "reflect":
        print("  /messages    打印 Generate / Critic / Improver 三个 memory")
        print("  /clear       清空所有 memory")
        print("  /rounds N    设置反思轮数 (默认 2)")
    print()


async def repl(provider: str, model: str | None, stream: bool = False,
               use_mcp: bool = False, mcp_mode: str = "sandbox",
               mcp_workspace: list[str] | None = None):
    model_name = model or DEFAULT_MODELS[provider]
    llm_config = _resolve_config(provider, model_name)
    current_mode = "react"
    max_iters = 10

    agents: dict = {}
    max_clarify = 3
    max_exec = 20
    reflection_rounds = 2

    # ── tool setup ──
    mcp_manager: MCPToolManager | None = None
    tool_registry: ToolRegistry | None = None

    if use_mcp:
        configs = create_default_configs(mode=mcp_mode, workspace=mcp_workspace)
        mcp_manager = await build_manager(configs)
    else:
        tool_registry = create_default_registry()

    def _tools() -> ToolRegistry | MCPToolManager:
        if mcp_manager:
            return mcp_manager
        return tool_registry  # type: ignore

    def _get_agent(mode: str):
        if mode not in agents:
            tools = _tools()
            if mode == "react":
                agents[mode] = _build_react(llm_config, tools, max_iters)
            elif mode == "plan":
                agents[mode] = _build_plan(llm_config, tools)
            elif mode == "reflect":
                agents[mode] = _build_reflection(llm_config, tools)
        return agents[mode]

    _print_banner("AustereReAct", provider, model_name, mcp=use_mcp, stream=stream)

    try:
        while True:
            prompt_map = {"react": "You> ", "plan": "Task> ", "reflect": "Task> "}

            try:
                user_input = (await _read_prompt(prompt_map.get(current_mode, "> "))).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not user_input:
                continue

            # ── slash commands ──────────────────────────────────────────────

            if user_input.startswith("/"):
                parts = user_input.lower().split()
                cmd = parts[0]

                if cmd in ("/exit", "/quit"):
                    print("Goodbye!")
                    break

                elif cmd == "/mode":
                    if len(parts) < 2 or parts[1] not in ("react", "plan", "reflect"):
                        print(f"Usage: /mode <react|plan|reflect> (current: {current_mode})\n")
                        continue
                    new_mode = parts[1]
                    if new_mode != current_mode:
                        current_mode = new_mode
                        _print_banner(
                            {"react": "AustereReAct", "plan": "AusterePlanSolve", "reflect": "AustereReflection"}[current_mode],
                            provider, model_name, mcp=use_mcp, stream=stream,
                        )
                    else:
                        print(f"Already in {current_mode} mode.\n")
                    continue

                elif cmd == "/help":
                    _print_help(current_mode)
                    continue

                # react-specific commands
                elif current_mode == "react":
                    agent = _get_agent("react")
                    if cmd == "/messages":
                        print(f"\n--- Messages ({len(agent.memory.messages)}) ---")
                        for i, m in enumerate(agent.memory.messages):
                            role = m["role"]
                            content = m.get("content", "")
                            if role == "tool":
                                print(f"  [{i}] tool (id={m.get('tool_call_id')}): {content[:150]}")
                            elif role == "assistant" and m.get("tool_calls"):
                                names = [tc["function"]["name"] for tc in m["tool_calls"]]
                                args = [tc["function"]["arguments"] for tc in m["tool_calls"]]
                                print(f"  [{i}] assistant -> tool_calls: {list(zip(names, args))}")
                            elif role == "assistant":
                                reasoning = m.get("reasoning") or m.get("reasoning_content") or ""
                                if reasoning:
                                    print(f"  [{i}] assistant (reasoning: {reasoning[:150]}): {content[:200]}")
                                else:
                                    print(f"  [{i}] assistant: {content[:200]}")
                            elif role == "user":
                                print(f"  [{i}] user: {content[:200]}")
                            elif role == "system":
                                print(f"  [{i}] system: {content[:150]}")
                        print()
                        continue
                    elif cmd == "/clear":
                        agent.memory.messages = [agent.memory.messages[0]]
                        agent.memory.current_tokens = 0
                        print("Conversation cleared.\n")
                        continue
                    elif cmd == "/stats":
                        mem = agent.memory
                        print(f"Messages: {len(mem.messages)}  |  Tokens: {mem.current_tokens:,} / {mem.max_tokens:,}  ({mem.get_usage_percent():.1f}%)\n")
                        continue

                # plan-specific commands
                elif current_mode == "plan":
                    agent = _get_agent("plan")
                    if cmd == "/messages":
                        _print_memory(agent.plan_memory, "Plan Memory")
                        _print_memory(agent.executor_memory, "Executor Memory")
                        _print_memory(agent.summary_memory, "Summary Memory")
                        print()
                        continue
                    elif cmd == "/clear":
                        agent.reset_memory()
                        print("All memories cleared.\n")
                        continue
                    elif cmd == "/clarify":
                        if len(parts) > 1:
                            try:
                                max_clarify = int(parts[1])
                                print(f"Max clarify rounds set to {max_clarify}\n")
                            except ValueError:
                                print(f"Invalid number: {parts[1]}\n")
                        else:
                            print(f"Max clarify rounds: {max_clarify}\n")
                        continue
                    elif cmd == "/exec":
                        if len(parts) > 1:
                            try:
                                max_exec = int(parts[1])
                                print(f"Max executor iterations set to {max_exec}\n")
                            except ValueError:
                                print(f"Invalid number: {parts[1]}\n")
                        else:
                            print(f"Max executor iterations: {max_exec}\n")
                        continue

                # reflect-specific commands
                elif current_mode == "reflect":
                    agent = _get_agent("reflect")
                    if cmd == "/messages":
                        _print_memory(agent.generate_memory, "Generate Memory")
                        _print_memory(agent.critic_memory, "Critic Memory")
                        _print_memory(agent.improve_memory, "Improver Memory")
                        print()
                        continue
                    elif cmd == "/clear":
                        agent.reset_memory()
                        print("All memories cleared.\n")
                        continue
                    elif cmd == "/rounds":
                        if len(parts) > 1:
                            try:
                                reflection_rounds = int(parts[1])
                                print(f"Reflection rounds set to {reflection_rounds}\n")
                            except ValueError:
                                print(f"Invalid number: {parts[1]}\n")
                        else:
                            print(f"Reflection rounds: {reflection_rounds}\n")
                        continue

                print(f"Unknown command: {cmd}. Type /help for available commands.\n")
                continue

            # ── run agent ────────────────────────────────────────────────────

            print()
            try:
                if current_mode == "react":
                    await run_react(_get_agent("react"), user_input, stream=stream)
                elif current_mode == "plan":
                    await run_plan(_get_agent("plan"), user_input, max_clarify, max_exec, stream=stream)
                elif current_mode == "reflect":
                    await run_reflection(_get_agent("reflect"), user_input, max_iters, reflection_rounds, stream=stream)
            except Exception as e:
                print(f"\n[ERROR] {e}\n")
    finally:
        if mcp_manager:
            await mcp_manager.close()


# ── main ──────────────────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="Agentic Learn — 统一交互式 REPL")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--stream", action="store_true", help="Enable streaming output")
    parser.add_argument("--mcp", action="store_true", help="Use MCP tool servers instead of in-process ToolRegistry")
    parser.add_argument("--mcp-mode", default="sandbox", choices=["sandbox", "host"],
                        help="MCP tool mode: sandbox (safe tools only by default) or host (workspace-restricted)")
    parser.add_argument("--mcp-workspace", default=None,
                        help="Comma-separated allowed paths for MCP host mode (e.g. /home/user/projects,/tmp/sandbox)")
    args = parser.parse_args()

    workspace = None
    if args.mcp_workspace:
        workspace = [p.strip() for p in args.mcp_workspace.split(",") if p.strip()]

    asyncio.run(repl(
        args.provider, args.model, stream=args.stream,
        use_mcp=args.mcp, mcp_mode=args.mcp_mode, mcp_workspace=workspace,
    ))


if __name__ == "__main__":
    main()

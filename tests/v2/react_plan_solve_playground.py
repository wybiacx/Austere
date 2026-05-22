#!/usr/bin/env python3
"""core_v2 ReAct + auxiliary Plan-Solve playground.

Usage:
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py --provider openrouter
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py --provider local --model Qwen3.6-27B
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py --tools mcp

Commands:
  /exit, /quit    Exit
  /messages       Print memory items
  /artifacts      Print artifacts stored by completed runs
  /tools          Print available tools
  /approval       Toggle manual/auto approval
  /clear          Clear conversation memory
  /stats          Print run/step usage
  /help           Show commands
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))
sys.path.insert(0, os.path.dirname(__file__))

from app.config import resolve_config
from core.llm.factory import LLMFactory
from core_v2.agents import build_react_plan_solve_graph
from core_v2.orchestration.engine import GraphEngine
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor
from react_playground import (
    PlaygroundState,
    build_tool_executor,
    close_tool_provider,
    _new_memory,
    _on_event,
    _print_artifacts,
    _print_help,
    _print_messages,
    _print_stats,
    _print_tools,
)


async def _run_turn(
    state: PlaygroundState,
    *,
    llm,
    executor: ToolExecutor,
    user_input: str,
    max_steps: int,
) -> None:
    state.memory.append_message({"role": "user", "content": user_input})
    run = Run(id=str(uuid.uuid4()), memory=state.memory)
    graph = build_react_plan_solve_graph(llm, executor)
    await GraphEngine(max_steps=max_steps).run(graph, run, on_event=_on_event)
    state.runs.append(run)
    print()


async def interactive_loop(
    provider: str,
    model: str | None,
    max_steps: int,
    *,
    tools: str,
    mcp_mode: str,
    mcp_servers: str | None,
    mcp_workspace: str | None,
    auto_approve: bool,
) -> None:
    llm_config = resolve_config(provider, model)
    llm = LLMFactory.create_llm(**llm_config)
    state = PlaygroundState(memory=_new_memory(), auto_approve=auto_approve)
    executor, tool_provider = await build_tool_executor(
        state,
        tools=tools,
        mcp_mode=mcp_mode,
        mcp_servers=mcp_servers,
        mcp_workspace=mcp_workspace,
    )

    print(f"\n{'=' * 64}")
    print("  core_v2 ReAct + Auxiliary Plan-Solve Playground")
    print(f"  Provider: {llm_config['provider']}")
    print(f"  Model:    {llm.model_name}")
    print(f"  Tools:    {tools} ({len(executor.schemas())} schemas)")
    print(f"  Approval: {'auto' if state.auto_approve else 'manual'}")
    print("  Type /help for commands, /exit to quit")
    print(f"{'=' * 64}\n")

    try:
        while True:
            try:
                user_input = input("You> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("Goodbye!")
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                cmd = user_input.lower().split()[0]
                if cmd in ("/exit", "/quit"):
                    print("Goodbye!")
                    break
                if cmd == "/messages":
                    _print_messages(state.memory)
                    continue
                if cmd == "/artifacts":
                    _print_artifacts(state.runs)
                    continue
                if cmd == "/tools":
                    _print_tools(executor)
                    continue
                if cmd == "/approval":
                    state.auto_approve = not state.auto_approve
                    print(f"Approval mode: {'auto' if state.auto_approve else 'manual'}\n")
                    continue
                if cmd == "/clear":
                    state.memory = _new_memory()
                    state.runs.clear()
                    print("Conversation cleared.\n")
                    continue
                if cmd == "/stats":
                    _print_stats(state.runs, state.memory)
                    print()
                    continue
                if cmd == "/help":
                    _print_help()
                    print()
                    continue
                print(f"Unknown command: {cmd}. Type /help for available commands.\n")
                continue

            try:
                await _run_turn(
                    state,
                    llm=llm,
                    executor=executor,
                    user_input=user_input,
                    max_steps=max_steps,
                )
            except Exception as exc:
                print(f"\n[ERROR] {exc}\n")
    finally:
        await close_tool_provider(tool_provider)


def main() -> None:
    parser = argparse.ArgumentParser(description="core_v2 ReAct + auxiliary Plan-Solve playground")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--max-steps", type=int, default=30, help="Max graph steps per turn")
    parser.add_argument("--tools", default="local", choices=["local", "mcp"], help="Tool backend")
    parser.add_argument("--mcp-mode", default="sandbox", choices=["sandbox", "host"], help="MCP server mode")
    parser.add_argument("--mcp-servers", default=None, help="Comma-separated MCP servers: safe,filesystem,bash")
    parser.add_argument("--mcp-workspace", default=None, help="Comma-separated MCP host workspace paths")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve tools requiring approval")
    args = parser.parse_args()

    asyncio.run(
        interactive_loop(
            args.provider,
            args.model,
            args.max_steps,
            tools=args.tools,
            mcp_mode=args.mcp_mode,
            mcp_servers=args.mcp_servers,
            mcp_workspace=args.mcp_workspace,
            auto_approve=args.auto_approve,
        )
    )


if __name__ == "__main__":
    main()

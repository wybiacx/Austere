#!/usr/bin/env python3
"""core_v2 ReAct + auxiliary Plan-Solve playground.

Usage:
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py --provider openrouter
  PYTHONPATH=. uv run python tests/v2/react_plan_solve_playground.py --provider local --model Qwen3.6-27B

Commands:
  /exit, /quit    Exit
  /messages       Print memory items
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
    _build_provider,
    _new_memory,
    _on_event,
    _print_help,
    _print_messages,
    _print_stats,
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


async def interactive_loop(provider: str, model: str | None, max_steps: int) -> None:
    llm_config = resolve_config(provider, model)
    llm = LLMFactory.create_llm(**llm_config)
    executor = ToolExecutor(_build_provider())
    state = PlaygroundState(memory=_new_memory())

    print(f"\n{'=' * 64}")
    print("  core_v2 ReAct + Auxiliary Plan-Solve Playground")
    print(f"  Provider: {llm_config['provider']}")
    print(f"  Model:    {llm.model_name}")
    print("  Type /help for commands, /exit to quit")
    print(f"{'=' * 64}\n")

    while True:
        try:
            user_input = input("You> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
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


def main() -> None:
    parser = argparse.ArgumentParser(description="core_v2 ReAct + auxiliary Plan-Solve playground")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--max-steps", type=int, default=30, help="Max graph steps per turn")
    args = parser.parse_args()

    asyncio.run(interactive_loop(args.provider, args.model, args.max_steps))


if __name__ == "__main__":
    main()

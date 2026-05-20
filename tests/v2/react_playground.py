#!/usr/bin/env python3
"""core_v2 ReAct playground.

Usage:
  PYTHONPATH=. uv run python tests/v2/react_playground.py
  PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
  PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B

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
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from app.config import ROLE_PROMPT, resolve_config
from core.llm.factory import LLMFactory
from core.tools.calculator import CALCULATOR_SCHEMA, calculator
from core.tools.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from core.tools.python_exec import RUN_PYTHON_SCHEMA, run_python
from core_v2.agents import build_react_graph
from core_v2.context.memory_store import ItemKind, MemoryStore
from core_v2.orchestration.engine import GraphEngine
from core_v2.runtime.event import Event, EventKind
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.providers.local import LocalToolProvider


_THINKING = "\033[2m\033[48;5;235m"
_TOOL_CALL = "\033[33m"
_TOOL_RESULT = "\033[36m"
_RESET = "\033[0m"


@dataclass
class PlaygroundState:
    memory: MemoryStore
    runs: list[Run] = field(default_factory=list)


def _build_provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        name="calculator",
        description=(
            "Safely evaluate a mathematical expression. Supports arithmetic, "
            "comparisons, math module functions, and simple builtins."
        ),
        parameters=CALCULATOR_SCHEMA,
        func=calculator,
    )
    provider.register(
        name="get_current_time",
        description="Get the current UTC date and time. Optionally accepts a strftime format string.",
        parameters=CURRENT_TIME_SCHEMA,
        func=get_current_time,
    )
    provider.register(
        name="run_python",
        description=(
            "Execute a Python code snippet and capture stdout/stderr. "
            "Use print() to output results."
        ),
        parameters=RUN_PYTHON_SCHEMA,
        func=run_python,
    )
    return provider


def _new_memory() -> MemoryStore:
    memory = MemoryStore()
    memory.append_message({"role": "system", "content": ROLE_PROMPT})
    return memory


def _print_help() -> None:
    print("Commands:")
    print("  /exit, /quit    Exit")
    print("  /messages       Print memory items")
    print("  /clear          Clear conversation memory")
    print("  /stats          Print run/step usage")
    print("  /help           Show commands")


def _print_messages(memory: MemoryStore) -> None:
    items = list(memory.items())
    print(f"\n--- Memory ({len(items)} items) ---")
    for i, item in enumerate(items):
        content = item.content
        if item.kind == ItemKind.TOOL_RESULT:
            observation = content
            print(
                f"[{i}] tool {observation.tool_name} id={observation.tool_call_id} "
                f"status={observation.result.status}: {observation.result.text[:300]}"
            )
            continue
        if item.kind != ItemKind.MESSAGE:
            print(f"[{i}] {item.kind}: {str(content)[:240]}")
            continue

        role = content.get("role", "")
        text = str(content.get("content", ""))
        if role == "assistant" and content.get("tool_calls"):
            calls = [
                (tc["function"]["name"], tc["function"].get("arguments", ""))
                for tc in content["tool_calls"]
            ]
            print(f"[{i}] assistant -> tool_calls: {calls}")
        elif role == "tool":
            print(f"[{i}] tool id={content.get('tool_call_id')}: {text[:300]}")
        else:
            print(f"[{i}] {role}: {text[:300]}")
    print()


def _print_stats(runs: list[Run], memory: MemoryStore) -> None:
    steps = [step for run in runs for step in run.state.steps]
    total_tokens = sum(step.usage.total_tokens for step in steps)
    print(
        f"Runs: {len(runs)}  |  Steps: {len(steps)}  |  "
        f"Memory items: {len(memory)}  |  Tokens: {total_tokens:,}"
    )
    if steps:
        by_node: dict[str, int] = {}
        for step in steps:
            by_node[step.node_id] = by_node.get(step.node_id, 0) + 1
        print(f"Steps by node: {by_node}")


def _format_tool_args(payload: dict) -> str:
    name = payload.get("name", "")
    args = payload.get("arguments", {})
    return f"{name}({args})"


def _on_event(event: Event) -> None:
    kind = event.kind
    payload = event.payload
    if kind == EventKind.TEXT_DELTA:
        print(payload.get("text", ""), end="", flush=True)
    elif kind == EventKind.THINKING_DELTA:
        print(f"{_THINKING}{payload.get('text', '')}{_RESET}", end="", flush=True)
    elif kind == EventKind.TOOL_CALL_STARTED:
        print(f"\n{_TOOL_CALL}[Tool Call] {_format_tool_args(payload)}{_RESET}")
    elif kind == EventKind.TOOL_CALL_COMPLETED:
        print(f"{_TOOL_RESULT}[Tool Result] {payload.get('text', '')}{_RESET}")
    elif kind == EventKind.TOOL_DENIED:
        print(f"\n[Tool Denied] {payload.get('name', '')}: {payload.get('text', '')}")
    elif kind == EventKind.NODE_FAILED:
        print(f"\n[Node Failed] {payload}")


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
    graph = build_react_graph(llm, executor)
    engine = GraphEngine(max_steps=max_steps)
    await engine.run(graph, run, on_event=_on_event)
    state.runs.append(run)
    print()


async def interactive_loop(provider: str, model: str | None, max_steps: int) -> None:
    llm_config = resolve_config(provider, model)
    llm = LLMFactory.create_llm(**llm_config)
    executor = ToolExecutor(_build_provider())
    state = PlaygroundState(memory=_new_memory())

    print(f"\n{'=' * 56}")
    print("  core_v2 ReAct Playground")
    print(f"  Provider: {llm_config['provider']}")
    print(f"  Model:    {llm.model_name}")
    print("  Type /help for commands, /exit to quit")
    print(f"{'=' * 56}\n")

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
    parser = argparse.ArgumentParser(description="core_v2 ReAct playground")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--max-steps", type=int, default=30, help="Max graph steps per turn")
    args = parser.parse_args()

    asyncio.run(interactive_loop(args.provider, args.model, args.max_steps))


if __name__ == "__main__":
    main()

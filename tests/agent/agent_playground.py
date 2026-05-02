#!/usr/bin/env python3
"""Agent playground — 手动集成测试，观察 Agent 的完整 tool-calling 流程。

Usage:
  # 默认跑全部预设场景
  PYTHONPATH=. python tests/agent/agent_playground.py

  # 指定模型
  PYTHONPATH=. python tests/agent/agent_playground.py --model deepseek-v4-pro

  # 自定义单条 prompt
  PYTHONPATH=. python tests/agent/agent_playground.py --prompt "帮我算一下 sqrt(256) + 100"

Requires: DEEPSEEK_API_KEY in environment or .env
"""

import os
import sys
import json
import asyncio
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.agent.base import BaseAgent
from core.tools import create_default_registry


# ── builder ─────────────────────────────────────────────────────────────────


def _build_agent(model_name="deepseek-v4-flash", max_iterations=10):
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print("[FATAL] DEEPSEEK_API_KEY not found in environment")
        sys.exit(1)

    registry = create_default_registry()
    return BaseAgent(
        name="playground",
        role_prompt=(
            "You are a helpful assistant with access to tools. "
            "Use the calculator for math, run_python for data analysis, "
            "and get_current_time when you need the current date/time. "
            "Always use tools when appropriate rather than guessing."
        ),
        tool_registry=registry,
        llm_config={
            "provider": "deepseek",
            "model_name": model_name,
            "api_key": api_key,
            "temperature": 0.3,
        },
        max_iterations=max_iterations,
    )


# ── helpers ─────────────────────────────────────────────────────────────────


def _sep(title: str):
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print("=" * 60)


def _print_messages(messages):
    for i, m in enumerate(messages):
        role = m["role"]
        content = m.get("content", "")
        if role == "tool":
            print(f"  [{i}] {role} (id={m.get('tool_call_id')}): {content[:200]}")
        elif role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            args = [tc["function"]["arguments"] for tc in m["tool_calls"]]
            print(f"  [{i}] {role} -> tool_calls: {list(zip(names, args))}")
        else:
            print(f"  [{i}] {role}: {content[:300]}")


# ── default cases ───────────────────────────────────────────────────────────


async def case_calculator(llm_agent: BaseAgent):
    _sep("Calculator")
    result = await llm_agent.run("Calculate sqrt(256) * (3 + 5)")
    print(f"Final: {result}")


async def case_multi_tool(llm_agent: BaseAgent):
    _sep("Multi-Tool")
    result = await llm_agent.run(
        "What is 123 * 456? And what is the current UTC time?"
    )
    print(f"Final: {result}")


async def case_python_exec(llm_agent: BaseAgent):
    _sep("Python Exec")
    result = await llm_agent.run(
        "Use Python to generate the first 10 Fibonacci numbers and compute their sum."
    )
    print(f"Final: {result}")


async def case_no_tool(llm_agent: BaseAgent):
    _sep("No Tool Needed")
    result = await llm_agent.run("用中文介绍一下你自己，一句话。")
    print(f"Final: {result}")


DEFAULT_CASES = [
    ("Calculator", case_calculator),
    ("Multi-Tool", case_multi_tool),
    ("Python Exec", case_python_exec),
    ("No Tool", case_no_tool),
]


# ── custom mode ─────────────────────────────────────────────────────────────


async def run_custom(model: str, prompt: str, max_iter: int):
    agent = _build_agent(model_name=model, max_iterations=max_iter)
    result = await agent.run(prompt)
    print(f"Final: {result}")
    print(f"\n--- Messages ({len(agent.memory.messages)}) ---")
    _print_messages(agent.memory.messages)


# ── main ────────────────────────────────────────────────────────────────────


async def run_default(model: str, max_iter: int):
    agent = _build_agent(model_name=model, max_iterations=max_iter)
    for name, fn in DEFAULT_CASES:
        try:
            await fn(agent)
        except Exception as e:
            print(f"[FAIL] {name}: {e}")
    _sep("Message Trace")
    _print_messages(agent.memory.messages)


def main():
    parser = argparse.ArgumentParser(
        description="Agent playground — manual integration test"
    )
    parser.add_argument(
        "--model",
        default="deepseek-v4-flash",
        help="Model name (default: deepseek-v4-flash)",
    )
    parser.add_argument(
        "--prompt",
        default=None,
        help="Custom single prompt; if omitted, runs all default cases",
    )
    parser.add_argument(
        "--max-iter",
        type=int,
        default=10,
        help="Max tool-calling iterations (default: 10)",
    )
    args = parser.parse_args()

    if args.prompt:
        asyncio.run(run_custom(args.model, args.prompt, args.max_iter))
    else:
        asyncio.run(run_default(args.model, args.max_iter))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Agent playground — 手动集成测试，观察 Agent 的完整 tool-calling 流程。

Usage:
  # 使用 DeepSeek（默认），跑全部预设场景
  PYTHONPATH=. python tests/agent/agent_playground.py

  # 使用 OpenRouter
  PYTHONPATH=. python tests/agent/agent_playground.py --provider openrouter

  # 指定模型
  PYTHONPATH=. python tests/agent/agent_playground.py --model deepseek-v4-pro

  # 使用流式输出（run_with_stream）
  PYTHONPATH=. python tests/agent/agent_playground.py --stream

  # 自定义单条 prompt
  PYTHONPATH=. python tests/agent/agent_playground.py --prompt "帮我算一下 sqrt(256) + 100"

  # OpenRouter + 流式 + 自定义 prompt
  PYTHONPATH=. python tests/agent/agent_playground.py --provider openrouter --stream --prompt "What is 2^10?"

  # 调整最大迭代次数
  PYTHONPATH=. python tests/agent/agent_playground.py --max-iter 5

Requires: DEEPSEEK_API_KEY or OPENROUTER_API_KEY in environment or .env
"""

import os
import sys
import json
import asyncio
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.agent.base import BaseAgent
from core.tools import create_default_registry

from core.logger import setup_logging
import logging

setup_logging(level=logging.NOTSET)


# ── builder ─────────────────────────────────────────────────────────────────


def _build_agent(provider="deepseek", model_name="deepseek-v4-flash", max_iterations=10):
    provider = provider.lower()
    if provider == "deepseek":
        api_key = os.getenv("DEEPSEEK_API_KEY")
    elif provider == "openrouter":
        api_key = os.getenv("OPENROUTER_API_KEY")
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
        llm_config=llm_config,
        max_iterations=max_iterations,
    )


# ── helpers ─────────────────────────────────────────────────────────────────


async def _run(agent: BaseAgent, prompt: str, stream: bool = False) -> str:
    if stream:
        result = await agent.run_with_stream(prompt)
        print()  # flush the streamed line before caller prints
        return result
    return await agent.run(prompt)


def _sep(title: str):
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print("=" * 60)


def _print_messages(messages):
    for i, m in enumerate(messages):
        role = m["role"]
        content = m.get("content", "")
        reasoning = m.get("reasoning") or m.get("reasoning_content") or ""
        if role == "tool":
            print(f"[{i}] {role} (id={m.get('tool_call_id')}): {content[:200]}")
        elif role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            args = [tc["function"]["arguments"] for tc in m["tool_calls"]]
            if reasoning:
                print(f"\033[2mreasoning: {reasoning[:300]}\033[0m")
            print(f"[{i}] {role} -> tool_calls: {list(zip(names, args))}")
        else:
            if reasoning:
                print(f"[{i}] {role} (\033[2m{reasoning[:200]}\033[0m): \n{content[:300]}")
            else:
                print(f"[{i}] {role}: \n{content[:300]}")


# ── default cases ───────────────────────────────────────────────────────────


async def case_calculator(llm_agent: BaseAgent, stream: bool = False):
    _sep("Calculator")
    result = await _run(llm_agent, "Calculate sqrt(256) * (3 + 5)", stream)
    print(f"Final: {result}")


async def case_multi_tool(llm_agent: BaseAgent, stream: bool = False):
    _sep("Multi-Tool")
    result = await _run(
        llm_agent,
        "What is 123 * 456? And what is the current UTC time?",
        stream,
    )
    print(f"Final: {result}")


async def case_python_exec(llm_agent: BaseAgent, stream: bool = False):
    _sep("Python Exec")
    result = await _run(
        llm_agent,
        "Use Python to generate the first 10 Fibonacci numbers and compute their sum.",
        stream,
    )
    print(f"Final: {result}")


async def case_no_tool(llm_agent: BaseAgent, stream: bool = False):
    _sep("No Tool Needed")
    result = await _run(llm_agent, "用中文介绍一下你自己，一句话。", stream)
    print(f"Final: {result}")


DEFAULT_CASES = [
    ("Calculator", case_calculator),
    ("Multi-Tool", case_multi_tool),
    ("Python Exec", case_python_exec),
    ("No Tool", case_no_tool),
]


# ── custom mode ─────────────────────────────────────────────────────────────


async def run_custom(provider: str, model: str, prompt: str, max_iter: int, stream: bool = False):
    agent = _build_agent(provider=provider, model_name=model, max_iterations=max_iter)
    result = await _run(agent, prompt, stream)
    print(f"Final: \n{result}")
    print(f"\n--- Messages ({len(agent.memory.messages)}) ---")
    _print_messages(agent.memory.messages)


# ── main ────────────────────────────────────────────────────────────────────


async def run_default(provider: str, model: str, max_iter: int, stream: bool = False):
    agent = _build_agent(provider=provider, model_name=model, max_iterations=max_iter)
    for name, fn in DEFAULT_CASES:
        try:
            await fn(agent, stream=stream)
        except Exception as e:
            print(f"[FAIL] {name}: {e}")
    _sep("Message Trace")
    _print_messages(agent.memory.messages)


DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
}


def main():
    parser = argparse.ArgumentParser(
        description="Agent playground — manual integration test"
    )
    parser.add_argument(
        "--provider",
        default="deepseek",
        choices=["deepseek", "openrouter"],
        help="LLM provider (default: deepseek)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model name (default: provider-specific, see DEFAULT_MODELS)",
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
    parser.add_argument(
        "--stream",
        action="store_true",
        default=False,
        help="Use streaming output (run_with_stream)",
    )
    args = parser.parse_args()

    model = args.model or DEFAULT_MODELS[args.provider]

    if args.prompt:
        asyncio.run(run_custom(args.provider, model, args.prompt, args.max_iter, stream=args.stream))
    else:
        asyncio.run(run_default(args.provider, model, args.max_iter, stream=args.stream))


if __name__ == "__main__":
    main()

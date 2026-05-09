#!/usr/bin/env python3
"""Interactive agent chat — 与 Agent 进行多轮对话的交互式 REPL。

Usage:
  PYTHONPATH=. python tests/agent/agent_playground2.py
  PYTHONPATH=. python tests/agent/agent_playground2.py --provider openrouter
  PYTHONPATH=. python tests/agent/agent_playground2.py --stream
  PYTHONPATH=. python tests/agent/agent_playground2.py --provider openrouter --stream --model openai/gpt-5.4-mini

Commands (type at the prompt):
  /exit, /quit    退出
  /messages       打印当前对话历史
  /clear          清空对话历史（保留 system prompt）
  /stats          打印 token 使用统计
  /help           显示帮助

Requires: DEEPSEEK_API_KEY or OPENROUTER_API_KEY in environment or .env
"""

import os
import sys
import asyncio
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.agent.base import BaseAgent
from core.tools import create_default_registry
from core.logger import setup_logging
import logging

setup_logging(level=logging.WARNING)  # quiet in interactive mode


# ── builder ─────────────────────────────────────────────────────────────────────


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
        name="playground2",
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


# ── interactive loop ───────────────────────────────────────────────────────────


def _print_messages(messages):
    for i, m in enumerate(messages):
        role = m["role"]
        content = m.get("content", "")
        reasoning = m.get("reasoning") or m.get("reasoning_content") or ""
        if role == "system":
            print(f"[{i}] system: {content[:200]}")
        elif role == "tool":
            print(f"[{i}] tool (id={m.get('tool_call_id')}): {content[:300]}")
        elif role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            args = [tc["function"]["arguments"] for tc in m["tool_calls"]]
            if reasoning:
                print(f"[{i}] assistant (reasoning: {reasoning[:200]}) -> tool_calls: {list(zip(names, args))}")
            else:
                print(f"[{i}] assistant -> tool_calls: {list(zip(names, args))}")
        elif role == "assistant":
            if reasoning:
                print(f"[{i}] assistant (reasoning: {reasoning[:200]}): {content[:300]}")
            else:
                print(f"[{i}] assistant: {content[:300]}")
        elif role == "user":
            print(f"[{i}] user: {content[:300]}")


def _print_stats(agent: BaseAgent):
    mem = agent.memory
    print(
        f"Messages: {len(mem.messages)}  |  "
        f"Tokens: {mem.current_tokens:,} / {mem.max_tokens:,}  "
        f"({mem.get_usage_percent():.1f}%)"
    )


def _print_help():
    print("Commands:")
    print("  /exit, /quit    退出")
    print("  /messages       打印当前对话历史")
    print("  /clear          清空对话历史（保留 system prompt）")
    print("  /stats          打印 token 使用统计")
    print("  /help           显示帮助")


async def interactive_loop(agent: BaseAgent, stream: bool = False):
    print(f"\n{'=' * 50}")
    print(f"  Interactive Agent Chat")
    print(f"  Provider: {agent.llm.__class__.__name__}")
    print(f"  Model:    {agent.llm.model_name}")
    print(f"  Stream:   {stream}")
    print(f"  Type /help for commands, /exit to quit")
    print(f"{'=' * 50}\n")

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
            elif cmd == "/messages":
                print(f"\n--- Messages ({len(agent.memory.messages)}) ---")
                _print_messages(agent.memory.messages)
                print()
                continue
            elif cmd == "/clear":
                agent.memory._messages = []
                agent.memory._token_count = 0
                print("Conversation cleared.\n")
                continue
            elif cmd == "/stats":
                _print_stats(agent)
                print()
                continue
            elif cmd == "/help":
                _print_help()
                print()
                continue
            else:
                print(f"Unknown command: {cmd}. Type /help for available commands.\n")
                continue

        print()
        try:
            if stream:
                result = await agent.run_with_stream(user_input)
            else:
                result = await agent.run(user_input)
                print(result)
            if result:
                print()
        except Exception as e:
            print(f"\n[ERROR] {e}\n")


# ── main ────────────────────────────────────────────────────────────────────────


DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
}


def main():
    parser = argparse.ArgumentParser(
        description="Interactive agent chat — multi-turn REPL"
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
        help="Model name (default: provider-specific)",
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
    agent = _build_agent(provider=args.provider, model_name=model, max_iterations=args.max_iter)

    asyncio.run(interactive_loop(agent, stream=args.stream))


if __name__ == "__main__":
    main()

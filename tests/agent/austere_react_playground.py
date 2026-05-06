#!/usr/bin/env python3
"""AustereReAct interactive chat — 多轮对话 REPL，演示 ReAct 控制流。

Usage:
  PYTHONPATH=. python tests/agent/austere_react_playground.py
  PYTHONPATH=. python tests/agent/austere_react_playground.py --provider openrouter
  PYTHONPATH=. python tests/agent/austere_react_playground.py --provider openrouter --model openai/gpt-5.4-mini

Commands:
  /exit, /quit    退出
  /messages       打印当前对话历史
  /clear          清空对话历史
  /stats          打印 token 使用统计
  /help           显示帮助
"""

import os
import sys
import asyncio
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.agent.austere_react import AustereReAct
from core.tools import create_default_registry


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
    return AustereReAct(
        name="austere-react",
        role_prompt=(
            "You are a helpful assistant with access to tools. "
            "Use the calculator for math, run_python for data analysis, "
            "and get_current_time when you need the current date/time. "
            "Always use tools when appropriate rather than guessing."
        ),
        tools=registry,
        llm_config=llm_config,
        max_iterations=max_iterations,
    )


# ── interactive loop ───────────────────────────────────────────────────────────


_THINKING_COLOR = "\033[2m\033[48;5;235m"
_RESET = "\033[0m"
_TOOL_COLOR = "\033[33m"
_TOOL_RESULT_COLOR = "\033[36m"


def _print_messages(messages):
    for i, m in enumerate(messages):
        role = m["role"]
        content = m.get("content", "")
        if role == "tool":
            print(f"[{i}] tool (id={m.get('tool_call_id')}): {content[:300]}")
        elif role == "assistant" and m.get("tool_calls"):
            names = [tc["function"]["name"] for tc in m["tool_calls"]]
            args = [tc["function"]["arguments"] for tc in m["tool_calls"]]
            print(f"[{i}] assistant -> tool_calls: {list(zip(names, args))}")
        elif role == "assistant":
            print(f"[{i}] assistant: {content[:300]}")
        elif role == "user":
            print(f"[{i}] user: {content[:300]}")


def _print_step(msgs: list[dict]):
    for m in msgs:
        role = m["role"]

        if role == "assistant":
            reasoning = m.get("reasoning") or m.get("reasoning_content") or ""
            if reasoning:
                print(f"{_THINKING_COLOR}[Thinking] {reasoning}{_RESET}")

            for tc in m.get("tool_calls") or []:
                print(f"{_TOOL_COLOR}[Tool Call] {tc['function']['name']}({tc['function']['arguments']}){_RESET}")

            content = m.get("content") or ""
            if content:
                print(f"[Answer] {content}")

        elif role == "tool":
            result = m.get("content", "")
            if len(result) > 300:
                result = result[:300] + "..."
            print(f"{_TOOL_RESULT_COLOR}[Tool Result] {result}{_RESET}")


def _print_stats(agent: AustereReAct):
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


async def interactive_loop(agent: AustereReAct):
    print(f"\n{'=' * 50}")
    print(f"  AustereReAct — Interactive Chat")
    print(f"  Provider: {agent.llm_config['provider']}")
    print(f"  Model:    {agent.llm.model_name}")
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
            before_count = len(agent.memory.messages)
            await agent.run(user_input)
            after_count = len(agent.memory.messages)
            new_msgs = agent.memory.messages[before_count:after_count]
            _print_step(new_msgs)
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
        description="AustereReAct interactive chat — multi-turn REPL"
    )
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--max-iter", type=int, default=10,
                        help="Max tool-calling iterations per turn")
    args = parser.parse_args()

    model = args.model or DEFAULT_MODELS[args.provider]
    agent = _build_agent(provider=args.provider, model_name=model, max_iterations=args.max_iter)
    asyncio.run(interactive_loop(agent))


if __name__ == "__main__":
    main()

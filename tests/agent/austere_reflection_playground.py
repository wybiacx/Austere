#!/usr/bin/env python3
"""AustereReflection interactive task runner — 演示 Generate → Critique → Improve 循环。

Usage:
  PYTHONPATH=. python tests/agent/austere_reflection_playground.py
  PYTHONPATH=. python tests/agent/austere_reflection_playground.py --provider openrouter
  PYTHONPATH=. python tests/agent/austere_reflection_playground.py --prompt "What is the square root of 2025?"

Commands:
  /exit, /quit    退出
  /messages       打印三个 memory 的消息
  /clear          清空所有 memory
  /rounds N       设置 reflection rounds
  /help           显示帮助
"""

import os
import sys
import asyncio
import argparse

sys.stdin.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.agent.austere_reflection import AustereReflection
from core.tools import create_default_registry


def _build_agent(provider="deepseek", model_name="deepseek-v4-flash"):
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
    return AustereReflection(
        name="austere-reflection",
        tools=registry,
        llm_config=llm_config,
    )


_THINKING = "\033[2m\033[48;5;235m"
_RESET = "\033[0m"
_TOOL_CALL = "\033[33m"
_TOOL_RESULT = "\033[36m"
_PHASE = "\033[1;35m"

_EVENT_STYLE = {
    "Thinking": _THINKING,
    "Tool Call": _TOOL_CALL,
    "Tool Result": _TOOL_RESULT,
}

def _on_event_styled(phase: str, event_type: str, detail: str):
    # Insert newline on transitions between different content types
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
    elif event_type == "Content":
        print(f"\n{_PHASE}[{phase}] Content:{_RESET}\n{detail}")
    else:
        print(f"{style}[{phase}][{event_type}] {detail}{reset}")


def _print_messages(memory, title: str):
    print(f"\n--- {title} ---")
    msgs = memory.messages
    for i, m in enumerate(msgs):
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


# ── interactive loop ───────────────────────────────────────────────────────────


def _print_help():
    print("Commands:")
    print("  /exit, /quit    退出")
    print("  /messages       打印三个 memory 的当前消息")
    print("  /clear          清空所有 memory")
    print("  /rounds N       设置 reflection rounds (默认 2)")
    print("  /help           显示帮助")


async def interactive_loop(agent: AustereReflection, max_iterations: int, stream: bool = False):
    stream_info = " [stream]" if stream else ""
    print(f"\n{'=' * 50}")
    print(f"  AustereReflection — Interactive Task Runner{stream_info}")
    print(f"  Provider: {agent.llm.__class__.__name__}")
    print(f"  Model:    {agent.llm.model_name}")
    print(f"  Type /help for commands, /exit to quit")
    print(f"{'=' * 50}\n")

    reflection_rounds = 2

    while True:
        try:
            user_input = input("Task> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            break

        if not user_input:
            continue

        if user_input.startswith("/"):
            cmd_parts = user_input.lower().split()
            cmd = cmd_parts[0]
            if cmd in ("/exit", "/quit"):
                print("Goodbye!")
                break
            elif cmd == "/messages":
                _print_messages(agent.generate_memory, "Generate Memory")
                _print_messages(agent.critic_memory, "Critic Memory")
                _print_messages(agent.improve_memory, "Improver Memory")
                print()
                continue
            elif cmd == "/clear":
                agent.reset_memory()
                print("All memories cleared.\n")
                continue
            elif cmd == "/rounds":
                if len(cmd_parts) > 1:
                    try:
                        reflection_rounds = int(cmd_parts[1])
                        print(f"Reflection rounds set to {reflection_rounds}\n")
                    except ValueError:
                        print(f"Invalid number: {cmd_parts[1]}\n")
                else:
                    print(f"Current reflection rounds: {reflection_rounds}\n")
                continue
            elif cmd == "/help":
                _print_help()
                print()
                continue
            else:
                print(f"Unknown command: {cmd}. Type /help for available commands.\n")
                continue

        try:
            if stream:
                result = await agent.run_stream(
                    user_input,
                    on_event=_on_event_styled,
                    max_iterations=max_iterations,
                    reflection_rounds=reflection_rounds,
                )
            else:
                result = await agent.run(
                    user_input,
                    on_event=_on_event_styled,
                    max_iterations=max_iterations,
                    reflection_rounds=reflection_rounds,
                )
        except Exception as e:
            print(f"\n[ERROR] {e}\n")
            continue

        print(f"\n{_PHASE}── Result ──{_RESET}")
        print(result)
        print()


# ── main ────────────────────────────────────────────────────────────────────────


DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
}


def main():
    parser = argparse.ArgumentParser(
        description="AustereReflection interactive task runner"
    )
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--prompt", default=None, help="One-shot task (non-interactive)")
    parser.add_argument("--max-iter", type=int, default=10,
                        help="Max tool-calling iterations per phase (default: 10)")
    parser.add_argument("--rounds", type=int, default=2,
                        help="Reflection rounds (default: 2)")
    parser.add_argument("--stream", action="store_true", help="Enable streaming output")
    args = parser.parse_args()

    model = args.model or DEFAULT_MODELS[args.provider]
    agent = _build_agent(provider=args.provider, model_name=model)

    if args.prompt:
        async def _one_shot():
            if args.stream:
                result = await agent.run_stream(
                    args.prompt,
                    on_event=_on_event_styled,
                    max_iterations=args.max_iter,
                    reflection_rounds=args.rounds,
                )
            else:
                result = await agent.run(
                    args.prompt,
                    on_event=_on_event_styled,
                    max_iterations=args.max_iter,
                    reflection_rounds=args.rounds,
                )
            print(f"\n{_PHASE}── Result ──{_RESET}")
            print(result)
        asyncio.run(_one_shot())
    else:
        asyncio.run(interactive_loop(agent, args.max_iter, stream=args.stream))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Quick e2e: verify reasoning_details survives streaming round-trip."""

import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.agent.base import BaseAgent
from core.tools.base import ToolRegistry


async def main():
    tools = ToolRegistry()
    agent = BaseAgent(
        name="test-agent",
        role_prompt="you are a helpful assistant. use tools if needed.",
        tool_registry=tools,
        llm_config={
            "provider": "openrouter",
            "model_name": "openai/gpt-5.4-mini",
            "api_key": os.getenv("OPENROUTER_API_KEY"),
            "extra_body": {"reasoning": {"enabled": True}},
        },
        max_iterations=1,
    )

    # Round 1: ask a reasoning question
    print("=== Round 1 ===")
    result = await agent.run_with_stream("strawberry 里有几个 r？")
    print(f"\n>>> content: {result}")

    # Inspect what's in memory
    msgs = agent.memory.get_context()
    for i, m in enumerate(msgs):
        keys = list(m.keys())
        rd = m.get("reasoning_details")
        reasoning = m.get("reasoning", m.get("reasoning_content"))
        print(f"[{i}] role={m['role']} keys={keys}")
        if rd:
            print(f"    reasoning_details: {len(rd)} item(s)")
            for item in rd:
                print(
                    f"      type={item['type']}, format={item.get('format')}, "
                    f"data={'<encrypted>' if item.get('data') else '<text:' + str(len(item.get('text', ''))) + '>'}"
                )
        if reasoning:
            preview = reasoning[:100] + "..." if len(reasoning) > 100 else reasoning
            print(f"    reasoning: {preview!r}")


if __name__ == "__main__":
    asyncio.run(main())

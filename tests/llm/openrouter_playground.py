#!/usr/bin/env python3
"""OpenRouter playground — 即兴测试，直接打印模型返回结果。

Usage:
  # 默认跑全部预设场景
  PYTHONPATH=. python tests/llm/openrouter_playground.py

  # 自定义单条 query
  PYTHONPATH=. python tests/llm/openrouter_playground.py --prompt "你是谁？"

  # 指定模型 + tool call
  PYTHONPATH=. python tests/llm/openrouter_playground.py \
      --model anthropic/claude-3-haiku --prompt "北京天气？" --tool

Requires: OPENROUTER_API_KEY in environment or .env
"""

import os
import sys
import json
import asyncio
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from core.llm.openrouter import OpenRouterLLM


def _build_llm(model_name="openai/gpt-5.4-mini"):
    api_key = os.getenv("OPENROUTER_API_KEY")
    base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    if not api_key:
        print("[FATAL] OPENROUTER_API_KEY not found in environment")
        sys.exit(1)
    return OpenRouterLLM(model_name=model_name, api_key=api_key, base_url=base_url)


def _sep(title: str):
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print("=" * 60)


# ── default cases ────────────────────────────────────────────────────────


async def case_simple_chat(llm):
    _sep("Simple Chat")
    msgs = [{"role": "user", "content": "用一句话介绍你自己"}]
    r = await llm.generate(msgs)
    print(f"Content: {r.message_raw.get('content')}")
    print(f"Usage:   {json.dumps(r.usage, ensure_ascii=False)}")


async def case_reasoning(_llm=None):
    _sep("Reasoning (openai/gpt-5.4-mini)")
    reasoner = _build_llm("openai/gpt-5.4-mini")
    msgs = [{"role": "user", "content": "strawberry 这个单词里有多少个 r？"}]
    r = await reasoner.generate(msgs, extra_body={"reasoning": {"enabled": True}})
    print(f"Parsed:  {json.dumps(r.message_raw, ensure_ascii=False, indent=2)}")
    print(f"Reasoning: {r.message_raw.get('reasoning')}")
    print(f"Content:   {r.message_raw.get('content')}")


async def case_tool_call(llm):
    _sep("Tool Call")
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "查询指定城市的天气",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        }
    ]
    msgs = [{"role": "user", "content": "北京今天天气怎么样？"}]
    r = await llm.generate(msgs, tools=tools)
    print(f"Tool calls: {json.dumps(r.message_raw.get('tool_calls', []), ensure_ascii=False, indent=2)}")
    print(f"Content:   {r.message_raw.get('content')}")


async def case_system_prompt(llm):
    _sep("System Prompt")
    msgs = [
        {"role": "system", "content": "你只能说中文，禁止输出英文。"},
        {"role": "user", "content": "say hello"},
    ]
    r = await llm.generate(msgs)
    print(f"Content: {r.message_raw.get('content')}")

async def case_json_format(llm):
    _sep("JSON Format")
    msgs = [{"role": "user", "content": "Return a JSON object with keys 'name' and 'age' for a fictional character."}]
    r = await llm.generate(msgs, response_format={"type": "json_object"})
    print(f"Content: {r.message_raw.get('content')}")
    try:
        parsed = json.loads(r.message_raw.get('content', ''))
        print(f"Parsed:  {json.dumps(parsed, ensure_ascii=False, indent=2)}")
    except json.JSONDecodeError:
        pass


DEFAULT_CASES = [
    ("Simple Chat", case_simple_chat),
    ("Reasoning", case_reasoning),
    ("Tool Call", case_tool_call),
    ("System Prompt", case_system_prompt),
    ("JSON Format", case_json_format),
]


# ── custom mode ───────────────────────────────────────────────────────────


async def run_custom(args):
    llm = _build_llm(model_name=args.model)
    msgs = [{"role": "user", "content": args.prompt}]

    if args.tool:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "test_tool",
                    "description": "A test tool",
                    "parameters": {
                        "type": "object",
                        "properties": {"x": {"type": "string"}},
                    },
                },
            }
        ]
        result = await llm.generate(msgs, tools=tools)
    else:
        result = await llm.generate(msgs)
    print(f"Parsed:  {json.dumps(result.message_raw, ensure_ascii=False, indent=2)}")
    if result.message_raw.get('reasoning'):
        print(f"Reasoning: {result.message_raw.get('reasoning')}")
    if result.message_raw.get('tool_calls'):
        print(f"ToolCall:  {json.dumps(result.message_raw.get('tool_calls'), ensure_ascii=False)}")
    print(f"Content:   {result.message_raw.get('content')}")
    print(f"Usage:     {json.dumps(result.usage, ensure_ascii=False)}")


# ── main ──────────────────────────────────────────────────────────────────


async def run_default():
    llm = _build_llm()
    for name, fn in DEFAULT_CASES:
        try:
            await fn(llm)
        except Exception as e:
            print(f"[FAIL] {name}: {e}")
    _sep("Done")


def main():
    parser = argparse.ArgumentParser(
        description="OpenRouter playground — fire-and-forget integration test"
    )
    parser.add_argument(
        "--model", default="openai/gpt-5.4-mini",
        help="Model name (default: openai/gpt-5.4-mini)"
    )
    parser.add_argument(
        "--prompt",
        default=None,
        help="Custom single prompt; if omitted, runs all default cases",
    )
    parser.add_argument(
        "--tool", action="store_true", help="Include a tool definition in the request"
    )
    args = parser.parse_args()

    if args.prompt:
        asyncio.run(run_custom(args))
    else:
        asyncio.run(run_default())


if __name__ == "__main__":
    main()

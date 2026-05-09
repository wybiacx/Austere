#!/usr/bin/env python3
"""Observe streaming responses at raw level for different model types.

Usage:
  PYTHONPATH=. uv run python tests/llm/test_stream_reasoning.py

Tests:
  1. openai/gpt-5.4-mini  with reasoning + tools  (encrypted reasoning_details)
  2. deepseek/deepseek-r1                        (plaintext reasoning_content)
  3. anthropic/claude-sonnet-4-20250514          (Claude reasoning)
"""

import os
import sys
import json
import asyncio

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))


async def dump_stream(label: str, model: str, messages: list, **extra_kwargs):
    """Stream a request and dump every unique/new field we encounter across chunks."""
    from openai import AsyncOpenAI

    api_key = os.getenv("OPENROUTER_API_KEY")
    base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    print(f"\n{'#' * 70}")
    print(f"#  {label}")
    print(f"#  Model: {model}")
    print(f"#  Extra kwargs: {json.dumps(extra_kwargs, default=str)}")
    print(f"{'#' * 70}")

    kwargs = dict(model=model, messages=messages, stream=True, **extra_kwargs)
    stream = await client.chat.completions.create(**kwargs)

    # Collect all unique field paths we see across deltas and chunks
    all_delta_fields = set()
    all_chunk_top_fields = set()
    reasoning_details_chunks = []
    chunk_count = 0

    async for chunk in stream:
        chunk_count += 1
        chunk_dict = chunk.model_dump(exclude_unset=True)
        all_chunk_top_fields.update(chunk_dict.keys())

        if chunk.choices:
            delta = chunk.choices[0].delta
            for k, v in delta:
                if v is not None:
                    all_delta_fields.add(k)
                    # Collect reasoning_details appearances
                    if k == "reasoning_details":
                        reasoning_details_chunks.append((chunk_count, v))
                    # Print tool_calls in detail
                    if k == "tool_calls":
                        for tc in v:
                            fn = tc.function
                            out = f"  [{chunk_count}] tool_call[{tc.index}]: id={tc.id!r}, name={fn.name!r}, args={fn.arguments!r}"
                            if len(out) > 200:
                                out = out[:200] + "..."
                            print(out)

    # Summary
    print(f"\n  Total chunks: {chunk_count}")
    print(f"  All chunk top-level keys: {sorted(all_chunk_top_fields)}")
    print(f"  All delta field names:    {sorted(all_delta_fields)}")

    if reasoning_details_chunks:
        print(f"\n  === reasoning_details (appeared in {len(reasoning_details_chunks)} chunks) ===")
        for cn, rd in reasoning_details_chunks:
            print(f"  Chunk #{cn}: {len(rd)} detail(s)")
            for item in rd:
                # Only print keys and short preview — don't dump the encrypted data blob
                print(f"    keys={list(item.keys())}")
                for rk, rv in item.items():
                    if rk == "data":
                        print(f"      {rk}: <{len(rv)} bytes base64>")
                    else:
                        print(f"      {rk}: {rv!r}")
    print()


async def main():
    # Test 1: GPT-5.4-mini with reasoning (encrypted)
    # await dump_stream(
    #     "GPT-5.4-mini + reasoning + tools",
    #     model="openai/gpt-5.4-mini",
    #     messages=[{"role": "user", "content": "strawberry 几个 r？一步步来。"}],
    #     tools=[
    #         {
    #             "type": "function",
    #             "function": {
    #                 "name": "count_letters",
    #                 "description": "Count a letter in a word",
    #                 "parameters": {
    #                     "type": "object",
    #                     "properties": {"word": {"type": "string"}, "letter": {"type": "string"}},
    #                     "required": ["word", "letter"],
    #                 },
    #             },
    #         }
    #     ],
    #     extra_body={"reasoning": {"enabled": True}},
    # )

    # Test 2: DeepSeek R1 (plaintext reasoning_content)
    await dump_stream(
        "DeepSeek R1 (plaintext reasoning)",
        model="deepseek/deepseek-r1",
        messages=[{"role": "user", "content": "9.11 和 9.9 哪个大？一步步推理。"}],
    )

    # Test 3: Claude Sonnet 4 (extended thinking)
    await dump_stream(
        "Claude Sonnet 4 (extended thinking)",
        model="anthropic/claude-sonnet-4-20250514",
        messages=[{"role": "user", "content": "strawberry 里有几个 r？一步步思考。"}],
        extra_body={"reasoning": {"enabled": True}},
    )


if __name__ == "__main__":
    asyncio.run(main())

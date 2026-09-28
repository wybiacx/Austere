"""Shared SDK-surface fakes and settings writer."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from austere.core.llm import StreamChunk


class _FinalOnlyLLM:
    def __init__(self, text: str = "ok"):
        self.text = text

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text=self.text)
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3})


class ToolThenAnswer:
    def __init__(self, name, arguments):
        self.name, self.arguments = name, arguments
        self.count = 0
        self.messages = []

    async def generate_stream(self, messages, tools=None):
        self.messages = messages
        self.count += 1
        if self.count == 1:
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id="call-1",
                tool_name=self.name,
                tool_args=json.dumps(self.arguments),
            )
        else:
            yield StreamChunk(delta_type="text", text="alternative answer")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class BlockingLLM:
    def __init__(self):
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()

    async def generate_stream(self, messages, tools=None):
        try:
            yield StreamChunk(delta_type="text", text="partial")
            self.entered.set()
            await asyncio.Event().wait()
        finally:
            self.exited.set()


def _write_settings(tmp_path, data: dict) -> Path:
    path = tmp_path / "setting.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path

"""Shared SDK-surface fixtures: a final-only LLM and a settings writer."""

from __future__ import annotations

import json
from pathlib import Path

from austere.core.llm import StreamChunk


class _FinalOnlyLLM:
    def __init__(self, text: str = "ok"):
        self.text = text

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text=self.text)
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3})


def _write_settings(tmp_path, data: dict) -> Path:
    path = tmp_path / "setting.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path

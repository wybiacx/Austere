"""Run the real host process with a scripted model.

``python -m tests.helpers.host_fake_llm SCRIPT.json [host args]``. The protocol,
transport and process are real; only ``LLMFactory.create_llm`` is replaced.

SCRIPT is ``{"responses": [...], "log": "<path>", "noise_on_create": bool}``.
Each model call consumes the next response (``{"text": "done"}`` once exhausted):

- ``{"text": "..."}`` or ``{"chunks": ["a", "b"]}``: streamed text.
- ``{"tools": [{"name": ..., "args": {...}, "id": "call-1"}]}``: tool calls.
- ``{"wait_file": "<path>", ...}``: block until the file exists, then the rest.
- ``{"raise": "message"}``: fail the model call.

Every call appends ``{"call": n, "texts": [...]}`` (one text per message) to ``log``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from austere.core.llm import LLMFactory, StreamChunk
from tests.helpers.llm_messages import llm_text


class ScriptedLLM:
    def __init__(self, script: dict):
        self.responses = list(script.get("responses", []))
        self.log = Path(script["log"]) if script.get("log") else None
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.log is not None:
            with self.log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"call": self.calls, "texts": [llm_text(m) for m in messages]}) + "\n")
        step = self.responses.pop(0) if self.responses else {"text": "done"}
        if "wait_file" in step:
            gate = Path(step["wait_file"])
            while not gate.exists():
                await asyncio.sleep(0.01)
        if "raise" in step:
            raise RuntimeError(step["raise"])
        for chunk in step.get("chunks", [step["text"]] if "text" in step else []):
            yield StreamChunk(delta_type="text", text=chunk)
        for index, tool in enumerate(step.get("tools", [])):
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=index,
                tool_id=tool.get("id", f"call-{self.calls}-{index}"),
                tool_name=tool["name"],
                tool_args=json.dumps(tool.get("args", {})),
            )
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})


def run(argv: list[str]) -> int:
    script = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    llm = ScriptedLLM(script)

    def create_llm(**kwargs):
        if script.get("noise_on_create"):
            # Runs after the host isolated stdout: neither may reach the protocol stream.
            print("noise from print()")
            os.write(1, b"noise from fd 1\n")
        return llm

    LLMFactory.create_llm = staticmethod(create_llm)
    from austere.host.server import main

    return main(argv[1:])


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))

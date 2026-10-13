"""Live tool output stays bounded without ending the turn.

A producer reads whatever accumulated since its last poll, so one delta can
carry megabytes; the SDK queue must neither take it whole nor die on it.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections import defaultdict

import pytest

import austere
from austere.api import stream as stream_module
from austere.api.stream import TurnStream
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.tools.flow.execution_context import LIVE_OUTPUT_DELTA_MAX_CHARS

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash output test")

# Writes `total` ASCII characters in 100-character lines, `batch` characters
# per flushed write with `pause` seconds between writes, then creates `marker`
# and, if given, waits for `gate` before exiting.
_GENERATOR = """\
import os, sys, time
total, batch, pause = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
marker, gate = sys.argv[4], (sys.argv[5] if len(sys.argv) > 5 else "")
line = "x" * 99 + "\\n"
written = 0
while written < total:
    size = min(batch, total - written)
    sys.stdout.write((line * (size // 100 + 1))[:size])
    sys.stdout.flush()
    written += size
    if pause:
        time.sleep(pause)
open(marker, "w").close()
deadline = time.monotonic() + 30
while gate and not os.path.exists(gate) and time.monotonic() < deadline:
    time.sleep(0.01)
"""


class _ScriptedLLM:
    """Each call takes the next step: ``(name, arguments, before)`` or final text."""

    def __init__(self, *steps):
        self.steps = list(steps)

    async def generate_stream(self, messages, tools=None):
        step = self.steps.pop(0) if self.steps else None
        if step is None:
            yield StreamChunk(delta_type="text", text="done")
        else:
            name, arguments, before = step
            if before is not None:
                await before()
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id=f"call-{name}-{len(self.steps)}",
                tool_name=name,
                tool_args=json.dumps(arguments() if callable(arguments) else arguments),
            )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


async def _approve(request):
    return austere.ApprovalDecision("approve")


def _config(tmp_path):
    return austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False)


def _command(tmp_path, total: int, batch: int, pause: float = 0.0, gate: bool = False) -> str:
    script = tmp_path / "generate.py"
    script.write_text(_GENERATOR, encoding="utf-8")
    args = [str(total), str(batch), str(pause), str(tmp_path / "written")]
    if gate:
        args.append(str(tmp_path / "gate"))
    return " ".join(f'"{part}"' for part in [sys.executable, str(script), *args])


async def _wait_for(path, timeout: float = 30) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not path.exists():
        assert asyncio.get_running_loop().time() < deadline, f"{path.name} never appeared"
        await asyncio.sleep(0.02)


def _delivered(events) -> dict[str, int]:
    """Characters accounted for per stream: delivered text plus reported omissions."""
    totals: dict[str, int] = defaultdict(int)
    for event in events:
        if isinstance(event, austere.ToolOutputDelta):
            totals[event.stream] += len(event.text) + event.omitted_chars
    return dict(totals)


async def _run(client, prompt: str) -> tuple[list, austere.TurnResult]:
    async with client.stream(prompt) as turn:
        events = [event async for event in turn]
        return events, await turn.result()


@posix_only
@pytest.mark.asyncio
async def test_a_fast_foreground_flood_is_bounded_and_completes(monkeypatch, tmp_path):
    total = 20_000_000
    command = _command(tmp_path, total, batch=1 << 20)
    llm = _ScriptedLLM(("bash", {"command": command, "explanation": "flood", "timeout": 120}, None))
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        events, result = await _run(client, "flood")

    assert result.status == "completed"
    deltas = [event for event in events if isinstance(event, austere.ToolOutputDelta)]
    assert deltas and all(len(event.text) <= LIVE_OUTPUT_DELTA_MAX_CHARS for event in deltas)
    assert any(event.omitted_chars for event in deltas)
    assert _delivered(events) == {"stdout": total}


@posix_only
@pytest.mark.asyncio
async def test_reading_a_large_background_backlog_is_bounded_and_completes(monkeypatch, tmp_path):
    total = 10_000_000
    command = _command(tmp_path, total, batch=1 << 20, gate=True)
    task_ids: list[str] = []
    llm = _ScriptedLLM(
        ("bash", {"command": command, "explanation": "backlog", "run_in_background": True}, None),
        # The whole backlog is written while the task still runs, so the first
        # poll of the wait sees all of it at once.
        ("bash_output", lambda: {"task_id": task_ids[0], "wait": 10}, lambda: _wait_for(tmp_path / "written")),
    )
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        async with client.stream("backlog") as turn:
            events = []
            async for event in turn:
                events.append(event)
                if isinstance(event, austere.BackgroundTaskStarted):
                    task_ids.append(event.task_id)
                elif isinstance(event, austere.ToolOutputDelta):
                    (tmp_path / "gate").touch()
            result = await turn.result()

    assert result.status == "completed"
    deltas = [event for event in events if isinstance(event, austere.ToolOutputDelta)]
    assert deltas and all(len(event.text) <= LIVE_OUTPUT_DELTA_MAX_CHARS for event in deltas)
    assert _delivered(events) == {"combined": total}


@posix_only
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limits,total,batch",
    [
        # Six queued events, a small per-delta cap: merges hit the cap.
        (
            {
                "austere.api.stream.MAX_BUFFER_EVENTS": 6,
                "austere.core.tools.flow.execution_context.LIVE_OUTPUT_DELTA_MAX_CHARS": 1000,
            },
            30_000,
            500,
        ),
        # A byte budget below the per-delta cap: merges trim to the budget.
        # It still holds the tool's own result (the whole 400 KB, cut to 50K).
        ({"austere.api.stream.MAX_BUFFER_BYTES": 200_000}, 400_000, 5000),
    ],
    ids=["events", "bytes"],
)
async def test_a_full_stream_merges_output_instead_of_ending_the_turn(monkeypatch, tmp_path, limits, total, batch):
    for target, value in limits.items():
        monkeypatch.setattr(target, value)
    command = _command(tmp_path, total, batch=batch, pause=0.02, gate=True)
    llm = _ScriptedLLM(("bash", {"command": command, "explanation": "slow reader", "timeout": 120}, None))
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kw: llm))

    async with austere.Client(_config(tmp_path), on_approval=_approve) as client:
        async with client.stream("slow reader") as turn:
            events = []
            async for event in turn:
                events.append(event)
                if isinstance(event, austere.ToolStarted):
                    # Stop reading while the tool writes; let the last poll land.
                    await _wait_for(tmp_path / "written")
                    await asyncio.sleep(0.3)
                    # The queue drains without yielding to the loop, so the
                    # tool cannot complete into a still-full queue.
                    (tmp_path / "gate").touch()
            result = await turn.result()

    assert result.status == "completed"
    deltas = [event for event in events if isinstance(event, austere.ToolOutputDelta)]
    assert any(event.omitted_chars for event in deltas)
    assert _delivered(events) == {"stdout": total}
    sequences = [event.sequence for event in events]
    assert sequences == sorted(sequences) and len(set(sequences)) == len(sequences)


# --- merging into a full queue, driven directly --------------------------------


def _output(text: str, omitted_chars: int = 0, sequence: int = 1) -> austere.ToolOutputDelta:
    return austere.ToolOutputDelta(
        run_id="r",
        turn_id="t",
        sequence=sequence,
        ts=0.0,
        tool_call_id="c",
        step_id="s",
        stream="stdout",
        text=text,
        omitted_chars=omitted_chars,
    )


def _full_stream(queued: austere.ToolOutputDelta, free_bytes: int) -> TurnStream:
    """A stream whose queue holds ``queued`` and has ``free_bytes`` left."""
    turn = TurnStream(None, None)
    size = stream_module._event_size(queued)
    turn._queue.append((queued, size))
    turn._bytes = stream_module.MAX_BUFFER_BYTES - free_bytes
    return turn


def test_merging_a_delta_with_its_own_gap_drops_the_older_text():
    # A producer-trimmed delta can be short: "AFTER\n" follows a 300001-char gap.
    turn = _full_stream(_output("BEFORE\n", omitted_chars=5), free_bytes=1 << 20)

    assert turn._merge_output(_output("AFTER\n", omitted_chars=300001, sequence=2))

    [(merged, size)] = turn._queue
    # The gap precedes all kept text, so the older text joins it.
    assert (merged.text, merged.omitted_chars) == ("AFTER\n", 5 + 7 + 300001)
    assert merged.sequence == 1 and size == stream_module._event_size(merged)


@pytest.mark.parametrize("char", ["x", "中", "\x01"], ids=["ascii", "cjk", "escapes"])
def test_merging_into_a_byte_budget_keeps_the_tail_that_fits(char):
    queued = _output("old\n")
    turn = _full_stream(queued, free_bytes=200_000)
    before = turn._bytes
    incoming = _output(char * LIVE_OUTPUT_DELTA_MAX_CHARS, sequence=2)

    assert turn._merge_output(incoming)

    [(merged, size)] = turn._queue
    assert size == stream_module._event_size(merged)
    assert turn._bytes == before - stream_module._event_size(queued) + size <= stream_module.MAX_BUFFER_BYTES
    assert len(merged.text) + merged.omitted_chars == len("old\n") + LIVE_OUTPUT_DELTA_MAX_CHARS
    # Close to the whole budget is kept, whatever each character costs.
    assert stream_module.MAX_BUFFER_BYTES - turn._bytes < 1000


def test_merging_fails_only_when_not_even_an_empty_delta_fits():
    turn = _full_stream(_output("old\n"), free_bytes=0)
    turn._bytes += 100  # the queue already overshoots: nothing can be kept

    assert not turn._merge_output(_output("中" * 10, sequence=2))

from __future__ import annotations

import asyncio
import json

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk
from tests.helpers.llm_messages import llm_text

REMINDER_TOOLS = {"reminder_create", "reminder_list", "reminder_cancel"}
DUE = "Session reminder(s) are due."
INVALIDATED = "Previously active reminder(s) are now invalid"


class _ScriptedLLM:
    """Each call takes the next step: ("tool", name, args[, gate]) or ("text", text)."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls: list[str] = []
        self.tool_names: list[set[str]] = []

    async def generate_stream(self, messages, tools=None):
        self.calls.append("\n".join(llm_text(message) for message in messages))
        self.tool_names.append({tool.name for tool in tools or ()})
        step = self.steps.pop(0) if self.steps else ("text", "done")
        if len(step) > 3:
            await step[3].wait()
        if step[0] == "tool":
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_id=f"call-{len(self.calls)}",
                tool_name=step[1],
                tool_args=json.dumps(step[2]),
            )
        else:
            yield StreamChunk(delta_type="text", text=step[1])
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _install(monkeypatch, llm) -> None:
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))


def _config(tmp_path, **overrides):
    values = {"provider": "deepseek", "workspace": tmp_path, "run_store": "memory", "read_settings": False}
    return austere.ClientConfig(**{**values, **overrides})


def _fast_timers(client: austere.Client, delay: float = 0.01) -> None:
    # Due in ``delay`` seconds whatever the agent asked for; the loop is real.
    registry = client._runtime.reminder_registry
    loop = asyncio.get_running_loop()
    registry._call_later = lambda _seconds, callback, *, context: loop.call_later(delay, callback, context=context)


_CREATE = ("tool", "reminder_create", {"message": "check the nightly backtest", "delay_seconds": 60})


@pytest.mark.asyncio
async def test_reminder_tools_are_off_by_default(monkeypatch, tmp_path):
    llm = _ScriptedLLM(("text", "hi"))
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path)) as client:
        await client.ask("hello")
    assert not REMINDER_TOOLS & llm.tool_names[0]

    with pytest.raises(austere.AustereConfigurationError, match="reminders"):
        await austere.ask("hello", config=_config(tmp_path, reminders=True))


@pytest.mark.asyncio
async def test_due_reminder_wakes_the_idle_client_once(monkeypatch, tmp_path):
    llm = _ScriptedLLM(_CREATE, ("text", "scheduled"), ("text", "following up"))
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path, reminders=True)) as client:
        _fast_timers(client)
        await client.ask("remind me")
        await asyncio.wait_for(client.wait_for_wake(), timeout=2)
        woke = await client.wake()
        with pytest.raises(austere.AustereStateError, match="No pending notification"):
            await client.wake()

    assert REMINDER_TOOLS <= llm.tool_names[0]
    assert DUE not in llm.calls[1]
    assert DUE in llm.calls[2] and llm.calls[2].count(DUE) == 1
    assert woke.answer == "following up"


@pytest.mark.asyncio
async def test_reminder_due_mid_turn_lands_at_the_next_injection_point(monkeypatch, tmp_path):
    due = asyncio.Event()
    llm = _ScriptedLLM(_CREATE, ("tool", "reminder_list", {}, due), ("text", "done"))
    _install(monkeypatch, llm)

    async with austere.Client(_config(tmp_path, reminders=True)) as client:
        _fast_timers(client)
        client._runtime.reminder_registry.set_listener(lambda: (client._session.notify_wake(), due.set()))
        await client.ask("remind me")
        status = client.status()

    assert DUE not in llm.calls[1]
    assert DUE in llm.calls[2]
    assert status.wake_pending is False


@pytest.mark.asyncio
async def test_loading_a_run_invalidates_its_reminders_and_tells_the_agent(monkeypatch, tmp_path):
    llm = _ScriptedLLM(_CREATE, ("text", "scheduled"), ("text", "noted"))
    _install(monkeypatch, llm)
    config = _config(tmp_path, reminders=True, run_store="sqlite", run_store_path=tmp_path / "runs")

    async with austere.Client(config) as seed:
        await seed.ask("remind me")
        run_id = seed.run_id

    async with austere.Client(config) as client:
        await client.load_run(run_id)
        await asyncio.wait_for(client.wait_for_wake(), timeout=2)
        await client.wake()

    assert INVALIDATED in llm.calls[2]
    assert DUE not in llm.calls[2]

from __future__ import annotations

import asyncio
import threading

import pytest

from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.execution_context import (
    defer_tool_commit,
    tool_execution_canceled,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


def _committing_provider(committed: list[str], *, cancel_after_body: bool) -> LocalToolProvider:
    provider = LocalToolProvider()

    async def committing_tool() -> str:
        assert defer_tool_commit(lambda: committed.append("applied")) is True
        if cancel_after_body:
            # Cancel with the body already finished: the CancelledError lands at
            # the invoker's last suspension point, after this result exists but
            # before anyone accepts it.
            asyncio.current_task().cancel()
        return "done"

    provider.register(
        "committing_tool",
        "Consumes state on success.",
        {"type": "object", "properties": {}},
        committing_tool,
    )
    return provider


def _commit_invocation() -> ToolInvocation:
    return ToolInvocation(
        tool_name="committing_tool",
        arguments={},
        run_id="run_deferred_commit",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )


@pytest.mark.asyncio
async def test_canceled_tool_call_signals_the_still_running_body():
    # asyncio.to_thread cannot be cancelled: after a user stop the body keeps
    # running with nowhere to return its result. It must be able to find that
    # out, or it goes on mutating durable state no one will ever observe.
    provider = LocalToolProvider()
    entered = threading.Event()
    finished = threading.Event()
    observed_cancel: list[bool] = []

    def slow_tool() -> str:
        entered.set()
        try:
            for _ in range(200):
                if tool_execution_canceled():
                    observed_cancel.append(True)
                    return "canceled"
                threading.Event().wait(0.05)
            observed_cancel.append(False)
            return "finished"
        finally:
            finished.set()

    provider.register("slow_tool", "Slow tool.", {"type": "object", "properties": {}}, slow_tool)
    executor = ToolExecutor(provider)
    invocation = ToolInvocation(
        tool_name="slow_tool",
        arguments={},
        run_id="run_cancel_signal",
        node_id="tools",
        step_id="step_1",
        tool_call_id="call_1",
    )

    task = asyncio.create_task(executor.execute(invocation, invocation_id="run_cancel_signal:step_1:call_1:0"))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await asyncio.to_thread(finished.wait, 5) is True
    assert observed_cancel == [True]


@pytest.mark.asyncio
async def test_cancel_after_the_body_returns_discards_its_deferred_commit():
    committed: list[str] = []
    executor = ToolExecutor(_committing_provider(committed, cancel_after_body=True))

    with pytest.raises(asyncio.CancelledError):
        await executor.execute(_commit_invocation(), invocation_id="run_deferred_commit:step_1:call_1:0")
    asyncio.current_task().uncancel()

    # The result was discarded, so the state change it stood for must not land.
    assert committed == []


@pytest.mark.asyncio
async def test_deferred_commit_applies_once_the_result_survives():
    committed: list[str] = []
    executor = ToolExecutor(_committing_provider(committed, cancel_after_body=False))

    outcome = await executor.execute(_commit_invocation(), invocation_id="run_deferred_commit:step_1:call_1:0")

    assert outcome.result.text == "done"
    assert committed == ["applied"]

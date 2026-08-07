from __future__ import annotations

import asyncio

import pytest

from austere.core.runtime.event import Event, EventKind
from austere.core.runtime.step import Usage
from austere.core.tools.assembly.first_party import (
    FirstPartyToolConfig,
    build_first_party_provider,
)
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.flow.execution_context import (
    ToolExecutionContext,
    reset_tool_execution_context,
    set_tool_execution_context,
)
from austere.core.tools.implementations.subagent import (
    SUBAGENT_TOOL_NAME,
    SubagentOutcome,
    SubagentRequest,
    build_subagent_provider,
    render_subagent_prompt,
)


def _outcome(**overrides) -> SubagentOutcome:
    defaults = dict(
        status="completed",
        answer="found it at core/paths.py:42",
        run_id="sub-run-1",
        model="test-model",
        steps=9,
        tool_call_count=3,
        duration_ms=1500,
        usage=Usage(
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            cache_hit_tokens=80,
            cache_miss_tokens=20,
            cache_write_tokens=10,
        ),
    )
    defaults.update(overrides)
    return SubagentOutcome(**defaults)


class _FakeExecutor:
    def __init__(self, outcome: SubagentOutcome | None = None, exc: BaseException | None = None):
        self.outcome = outcome
        self.exc = exc
        self.requests: list[SubagentRequest] = []
        self.on_event = None

    async def __call__(self, request, *, on_event=None):
        self.requests.append(request)
        self.on_event = on_event
        if self.exc is not None:
            raise self.exc
        return self.outcome


# --- registration --------------------------------------------------------


def test_spawn_tool_registration_contract():
    provider = build_subagent_provider(_FakeExecutor(_outcome()))
    definitions = provider.list()
    assert [d.name for d in definitions] == [SUBAGENT_TOOL_NAME]
    definition = definitions[0]
    assert definition.risk == RiskLevel.READS_FS
    assert definition.category == ToolCategory.SUBAGENT
    # Exploration is plan mode's main activity; the read-only subagent stays
    # inside the plan-mode tool surface.
    assert definition.planning.available is True
    assert definition.schema["required"] == ["task", "expected_output"]
    assert "read-only" in definition.description
    assert "expected_output" in definition.description
    assert "spawn further subagents" in definition.description


def test_first_party_includes_spawn_only_with_executor(tmp_path):
    workspace = [str(tmp_path)]
    without = build_first_party_provider(FirstPartyToolConfig(workspace=workspace))
    assert SUBAGENT_TOOL_NAME not in {d.name for d in without.list()}

    with_spawn = build_first_party_provider(
        FirstPartyToolConfig(workspace=workspace, subagent_executor=_FakeExecutor(_outcome()))
    )
    assert SUBAGENT_TOOL_NAME in {d.name for d in with_spawn.list()}


# --- outcome mapping ------------------------------------------------------


@pytest.mark.asyncio
async def test_spawn_success_maps_answer_and_metadata():
    provider = build_subagent_provider(_FakeExecutor(_outcome()))

    result = await provider.invoke(
        SUBAGENT_TOOL_NAME, {"task": "find path checks", "expected_output": "file:line list"}
    )

    assert result.status == "ok"
    assert result.text == "found it at core/paths.py:42"
    usage = result.display_metadata["subagent"]["usage"]
    assert usage["cache_hit_tokens"] == 80
    assert usage["cache_miss_tokens"] == 20
    assert usage["cache_write_tokens"] == 10
    assert usage["cache_hit_rate"] == 0.8
    assert result.display_metadata["subagent"]["run_id"] == "sub-run-1"
    assert result.data["status"] == "completed"


@pytest.mark.asyncio
async def test_spawn_partial_maps_to_error_with_trail():
    outcome = _outcome(
        status="partial",
        answer="draft: paths resolved in core/paths.py",
        failure_reason="graph exceeded max_auto_steps=6",
        explored=("read_file(core/paths.py)", "grep(pattern=resolve)", "(+4 more)"),
        tool_call_count=6,
    )
    provider = build_subagent_provider(_FakeExecutor(outcome))

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})

    assert result.status == "error"
    assert result.error == "graph exceeded max_auto_steps=6"
    assert result.text.startswith("[subagent did not finish: graph exceeded max_auto_steps=6]")
    assert "draft: paths resolved in core/paths.py" in result.text
    assert "Explored so far (6 tool calls):" in result.text
    assert "- (+4 more)" in result.text


@pytest.mark.asyncio
async def test_spawn_timeout_maps_to_timeout_status():
    outcome = _outcome(
        status="timeout",
        answer="",
        failure_reason="wall-clock limit 600s",
        explored=("glob(**/*.py)",),
    )
    provider = build_subagent_provider(_FakeExecutor(outcome))

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})

    assert result.status == "timeout"
    assert result.error is None
    assert result.text.startswith("[subagent timed out: wall-clock limit 600s]")
    assert "(no draft answer was produced)" in result.text


@pytest.mark.asyncio
async def test_spawn_error_outcome_maps_to_hint():
    outcome = _outcome(status="error", answer="", failure_reason="API key not configured")
    provider = build_subagent_provider(_FakeExecutor(outcome))

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})

    assert result.status == "error"
    assert "API key not configured" in result.text
    assert "setting.json" in result.text


@pytest.mark.asyncio
async def test_spawn_rejects_blank_arguments():
    executor = _FakeExecutor(_outcome())
    provider = build_subagent_provider(executor)

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "  ", "expected_output": "o"})

    assert result.status == "error"
    assert "expected_output is the output contract" in result.text
    assert executor.requests == []


@pytest.mark.asyncio
async def test_spawn_executor_exception_becomes_error_result():
    provider = build_subagent_provider(_FakeExecutor(exc=RuntimeError("provider exploded")))

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})

    assert result.status == "error"
    assert "RuntimeError: provider exploded" in result.text


# --- progress forwarding --------------------------------------------------


@pytest.mark.asyncio
async def test_spawn_forwards_progress_via_stream_sink():
    events_to_send = [
        Event(
            run_id="sub",
            step_id="s1",
            node_id="tools",
            kind=EventKind.TOOL_CALL_STARTED,
            payload={"name": "read_file", "arguments": {"file_path": "a.py"}},
        ),
        Event(run_id="sub", step_id="s1", node_id="tools", kind=EventKind.TOOL_DENIED, payload={"name": "write_file"}),
        Event(
            run_id="sub", step_id="s1", node_id="llm", kind=EventKind.TEXT_DELTA, payload={"text": "secret full text"}
        ),
    ] + [Event(run_id="sub", step_id=f"s{i}", node_id="gate", kind=EventKind.NODE_COMPLETED) for i in range(10)]

    class _EmittingExecutor(_FakeExecutor):
        async def __call__(self, request, *, on_event=None):
            for event in events_to_send:
                on_event(event)
            return _outcome()

    captured: list[dict] = []
    token = set_tool_execution_context(
        ToolExecutionContext(
            run_id="parent",
            step_id="p1",
            node_id="tools",
            invocation_id="inv-1",
            checkpoint_id="cp-1",
            stream_sink=captured.append,
        )
    )
    try:
        provider = build_subagent_provider(_EmittingExecutor())
        await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})
    finally:
        reset_tool_execution_context(token)

    text = "".join(chunk["text"] for chunk in captured)
    assert '→ read_file({"file_path": "a.py"})' in text
    assert "✗ denied: write_file" in text
    assert "… 10 steps so far" in text
    # streaming deltas must never leak into the parent's tool output
    assert "secret full text" not in text


@pytest.mark.asyncio
async def test_spawn_cancellation_not_swallowed():
    provider = build_subagent_provider(_FakeExecutor(exc=asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})


# --- subagent prompt ------------------------------------------------------


def test_render_subagent_prompt_carries_spec_fields():
    prompt = render_subagent_prompt(SubagentRequest(task="map the sandbox", expected_output="anchors only"))
    assert "read-only exploration subagent" in prompt
    assert "## TASK\nmap the sandbox" in prompt
    assert "## OUTPUT CONTRACT" in prompt
    assert prompt.endswith("anchors only")
    assert "Open questions" in prompt

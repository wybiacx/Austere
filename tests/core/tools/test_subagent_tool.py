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
    SUBAGENT_TOOL_CALL_MARKER,
    SUBAGENT_TOOL_NAME,
    SubagentOutcome,
    SubagentRequest,
    build_subagent_provider,
    render_subagent_prompt,
)
from austere.core.tools.implementations.subagent.tool import progress_action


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
    assert definition.schema["required"] == ["task", "expected_output", "task_summary"]
    # The display label is required like bash's explanation, and must be written
    # for the human: a label the model may skip is a label the panel never gets.
    summary = definition.schema["properties"]["task_summary"]["description"]
    assert "same language as the user's latest request" in summary
    assert "not sent to the subagent" in summary
    assert "read-only" in definition.description
    assert "expected_output" in definition.description
    assert "spawn further subagents" in definition.description
    # Capability honesty without a registry: the parameter is inert and no
    # notification will ever come, so the sync surface must not mention them.
    assert "run_in_background" not in definition.schema["properties"]
    assert "austere://subagent/" not in definition.description
    assert "Do NOT poll" not in definition.description
    assert "Progress streams while it runs" in definition.description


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
        SUBAGENT_TOOL_NAME,
        {"task": "find path checks", "expected_output": "file:line list", "task_summary": "path checks"},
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

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})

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

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})

    assert result.status == "timeout"
    assert result.error is None
    assert result.text.startswith("[subagent timed out: wall-clock limit 600s]")
    assert "(no draft answer was produced)" in result.text


@pytest.mark.asyncio
async def test_spawn_error_outcome_maps_to_hint():
    outcome = _outcome(status="error", answer="", failure_reason="API key not configured")
    provider = build_subagent_provider(_FakeExecutor(outcome))

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})

    assert result.status == "error"
    assert "API key not configured" in result.text
    assert "setting.json" in result.text


@pytest.mark.asyncio
async def test_spawn_rejects_blank_arguments():
    executor = _FakeExecutor(_outcome())
    provider = build_subagent_provider(executor)

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "  ", "expected_output": "o", "task_summary": "s"})

    assert result.status == "error"
    assert "expected_output is the output contract" in result.text
    assert executor.requests == []

    # The label is required the same way, and an OMITTED key lands on the same
    # branch: the tool takes a default so it answers with this readable, retryable
    # error instead of a TypeError out of invoke's func(**arguments).
    blank = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": " "})
    missing = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o"})
    assert blank.status == missing.status == "error"
    assert blank.text == missing.text
    assert "task_summary is one short phrase" in blank.text
    assert executor.requests == []


@pytest.mark.asyncio
async def test_spawn_executor_exception_becomes_error_result():
    provider = build_subagent_provider(_FakeExecutor(exc=RuntimeError("provider exploded")))

    result = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})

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
        await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})
    finally:
        reset_tool_execution_context(token)

    text = "".join(chunk["text"] for chunk in captured)
    assert f'{SUBAGENT_TOOL_CALL_MARKER}read_file({{"file_path": "a.py"}})' in text
    assert "✗ denied: write_file" in text
    # Node completions produce no line: the live head counts the marker above
    # and refreshes every frame, so a periodic "N steps so far" would only sit
    # next to it reading a staler number.
    assert progress_action(events_to_send[-1]) is None
    assert "steps so far" not in text
    # streaming deltas must never leak into the parent's tool output
    assert "secret full text" not in text


@pytest.mark.asyncio
async def test_spawn_cancellation_not_swallowed():
    provider = build_subagent_provider(_FakeExecutor(exc=asyncio.CancelledError()))

    with pytest.raises(asyncio.CancelledError):
        await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})


# --- subagent prompt ------------------------------------------------------


def test_render_subagent_prompt_carries_only_per_spawn_spec():
    # Identity, boundaries, and reporting rules live in the resident explorer
    # profile (one voice per surface); the per-spawn message is TASK +
    # OUTPUT CONTRACT alone.
    prompt = render_subagent_prompt(SubagentRequest(task="map the sandbox", expected_output="anchors only"))
    assert prompt.startswith("## TASK\nmap the sandbox")
    assert "## OUTPUT CONTRACT" in prompt
    assert prompt.endswith("anchors only")
    assert "read-only exploration subagent" not in prompt
    assert "Open questions" not in prompt


# --- background spawn -----------------------------------------------------


def _gated_executor():
    class _Gated:
        def __init__(self):
            self.release = asyncio.Event()

        async def __call__(self, request, *, on_event=None):
            await self.release.wait()
            return _outcome()

    return _Gated()


def _registry_for(tmp_path, executor, max_concurrent: int = 4):
    from austere.core.persistence.subagent_outputs import SubagentOutputStore
    from austere.core.tools.implementations.subagent.background import SubagentTaskRegistry

    return SubagentTaskRegistry(
        executor=executor,
        output_store=SubagentOutputStore(tmp_path / "runs"),
        max_concurrent=max_concurrent,
    )


def test_background_schema_and_kill_registration(tmp_path):
    sync_only = build_subagent_provider(_FakeExecutor(_outcome()))
    assert [d.name for d in sync_only.list()] == [SUBAGENT_TOOL_NAME]

    registry = _registry_for(tmp_path, _FakeExecutor(_outcome()))
    provider = build_subagent_provider(_FakeExecutor(_outcome()), registry=registry)
    by_name = {d.name: d for d in provider.list()}
    assert set(by_name) == {SUBAGENT_TOOL_NAME, "subagent_kill"}

    explore = by_name[SUBAGENT_TOOL_NAME]
    background = explore.schema["properties"]["run_in_background"]
    assert background["type"] == "boolean"
    assert background["default"] is True
    # run_in_background stays optional: required is unchanged.
    assert explore.schema["required"] == ["task", "expected_output", "task_summary"]
    assert "austere://subagent/" in explore.description
    # explore 描述 plan/react 两面共用,而 subagent_kill 是 planner-unlisted:
    # 静态文案不得指向一个 plan mode 下不存在的工具。
    assert "subagent_kill" not in explore.description

    kill = by_name["subagent_kill"]
    assert kill.risk == RiskLevel.MANAGES_PROCESS
    assert kill.category == ToolCategory.SUBAGENT
    assert kill.planning.available is False


@pytest.mark.asyncio
async def test_background_spawn_returns_stable_marker_and_uri(tmp_path):
    executor = _gated_executor()
    registry = _registry_for(tmp_path, executor)
    provider = build_subagent_provider(executor, registry=registry)

    result = await provider.invoke(
        SUBAGENT_TOOL_NAME,
        {
            "task": "map the code\nsecond line ignored",
            "expected_output": "anchors",
            "task_summary": "  摸清\n  路径处理  ",
        },
    )
    try:
        assert result.status == "ok"
        task_id = result.data["subagent_background"]["task_id"]
        first_line = result.text.splitlines()[0]
        # resume 扫描依赖的稳定标记,措辞锁定。
        assert first_line == f"[subagent task {task_id} started in background]"
        assert f"austere://subagent/{task_id}.md" in result.text
        assert "Do NOT poll" in result.text
        # 简报取 task_summary(空白折叠成一行),不再是 task 首行——展示面拿到的
        # 是模型写给人的标签,而不是写给子 agent 的规格文的残片。
        assert result.display_metadata["subagent_background"]["task"] == "摸清 路径处理"
        assert registry.tasks[task_id].task_brief == "摸清 路径处理"
        assert registry.tasks[task_id].status == "running"
    finally:
        await registry.aclose()


@pytest.mark.asyncio
async def test_background_spawn_over_cap_returns_error(tmp_path):
    executor = _gated_executor()
    registry = _registry_for(tmp_path, executor, max_concurrent=1)
    provider = build_subagent_provider(executor, registry=registry)

    first = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "one", "expected_output": "o", "task_summary": "first"})
    second = await provider.invoke(
        SUBAGENT_TOOL_NAME, {"task": "two", "expected_output": "o", "task_summary": "second"}
    )
    try:
        assert first.status == "ok"
        assert second.status == "error"
        assert "concurrency limit (1)" in second.text
        # 错误在 plan mode 同样出现,而 subagent_kill 在 plan 面不存在:
        # 建议必须两种模式下都可执行(等完成通知),不提 kill。
        assert "subagent_kill" not in second.text
        assert "wait for a completion notification" in second.text
    finally:
        await registry.aclose()


@pytest.mark.asyncio
async def test_explicit_sync_flag_bypasses_registry(tmp_path):
    registry = _registry_for(tmp_path, _FakeExecutor(_outcome()))
    provider = build_subagent_provider(_FakeExecutor(_outcome()), registry=registry)

    result = await provider.invoke(
        SUBAGENT_TOOL_NAME,
        {"task": "t", "expected_output": "o", "task_summary": "s", "run_in_background": False},
    )

    assert result.status == "ok"
    assert result.text == "found it at core/paths.py:42"
    assert registry.tasks == {}


@pytest.mark.asyncio
async def test_registry_none_falls_back_to_sync():
    provider = build_subagent_provider(_FakeExecutor(_outcome()))

    result = await provider.invoke(
        SUBAGENT_TOOL_NAME,
        {"task": "t", "expected_output": "o", "task_summary": "s", "run_in_background": True},
    )

    assert result.status == "ok"
    assert result.text == "found it at core/paths.py:42"


@pytest.mark.asyncio
async def test_subagent_kill_owner_scoping_and_messages(tmp_path):
    executor = _gated_executor()
    registry = _registry_for(tmp_path, executor)
    provider = build_subagent_provider(executor, registry=registry)

    def _ctx(run_id: str) -> ToolExecutionContext:
        return ToolExecutionContext(run_id=run_id, step_id="s", node_id="n", invocation_id="i", checkpoint_id="c")

    token = set_tool_execution_context(_ctx("run-a"))
    try:
        spawn = await provider.invoke(SUBAGENT_TOOL_NAME, {"task": "t", "expected_output": "o", "task_summary": "s"})
    finally:
        reset_tool_execution_context(token)
    task_id = spawn.data["subagent_background"]["task_id"]

    try:
        missing = await provider.invoke("subagent_kill", {"task_id": "feedbeef0000"})
        assert missing.status == "error"
        assert "no such subagent task" in missing.text

        token = set_tool_execution_context(_ctx("run-b"))
        try:
            foreign = await provider.invoke("subagent_kill", {"task_id": task_id})
        finally:
            reset_tool_execution_context(token)
        assert foreign.status == "error"
        assert "belongs to another run" in foreign.text
        assert registry.tasks[task_id].status == "running"

        token = set_tool_execution_context(_ctx("run-a"))
        try:
            killed = await provider.invoke("subagent_kill", {"task_id": task_id})
        finally:
            reset_tool_execution_context(token)
        assert killed.status == "ok"
        # kill 结果的稳定标记,resume 扫描依赖,措辞锁定。
        assert killed.text == f"[killed subagent task '{task_id}']"
    finally:
        await registry.aclose()

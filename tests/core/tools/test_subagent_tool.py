from __future__ import annotations

import asyncio
import json
import logging

import pytest

from austere.core.persistence.subagent_outputs import SubagentOutputStore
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
    subagent_tool_instruction,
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


@pytest.mark.parametrize("background", [False, True])
def test_spawn_description_limits_delegation_to_facts(tmp_path, background):
    executor = _FakeExecutor(_outcome())
    registry = _registry_for(tmp_path, executor) if background else None
    provider = build_subagent_provider(executor, registry=registry)
    definition = next(item for item in provider.list() if item.name == SUBAGENT_TOOL_NAME)
    description = definition.description
    assert "factual findings and evidence" in description
    assert "tracing call/data flow and branch conditions" in description
    assert "listing test inputs and assertions" in description
    assert "Do not delegate reviews, correctness verdicts" in description
    for excluded in (
        "bug classification",
        "severity/risk ranking",
        "root-cause diagnosis",
        "prioritization",
        "design choices",
        "recommendations",
        "acceptance decisions",
    ):
        assert excluded in description
    assert "must personally verify their critical evidence" in description
    assert "file:line evidence for each factual finding" in description
    assert "No-match reports must state the search scope" in description
    assert "returns only the conclusions" not in description
    assert "verifying a claim" not in description
    properties = definition.schema["properties"]
    assert "not reviews, diagnoses, or recommendations" in properties["task"]["description"]
    assert "Do not request judgments or recommendations" in properties["expected_output"]["description"]


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("persists", [False, True])
def test_delegation_instruction_keeps_judgments_with_main_agent(background, persists):
    content = " ".join(subagent_tool_instruction(background=background, persists=persists).content.split())
    assert "Scope both task and expected_output to fact collection" in content
    assert "Do not delegate reviews, correctness verdicts" in content
    assert "root-cause diagnosis" in content
    assert "recommendations, or acceptance decisions" in content
    assert "fact collection to support your own review, not the review itself" in content
    assert "After results arrive, personally read the critical evidence" in content
    assert "without re-reading everything" in content
    assert "Use its conclusions" not in content
    assert "Spot-check a few" not in content
    assert ("automatic completion notification" in content) is background
    assert ("Completed answers persist" in content) is persists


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
    assert result.display_metadata["subagent"]["failure_reason"] == outcome.failure_reason
    assert result.display_metadata["subagent"]["status"] == "partial"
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
    assert result.display_metadata["subagent"]["failure_reason"] == outcome.failure_reason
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


def test_progress_tool_call_line_stays_parseable_when_arguments_are_long():
    """进度行的参数 JSON 必须永远解析得动。

    前端(TUI)把参数解回来,用自己的只读文法重画这次调用,而不是把 JSON 摊给
    用户看。所以上界截的是**字符串值**:整串截断恰好会在最需要它的调用上
    (深绝对路径)吐出非法 JSON。
    """
    deep_path = "/home/dev/workspace/" + "nested/" * 20 + "frontend_integration.md"
    action = progress_action(
        Event(
            run_id="sub",
            step_id="s1",
            node_id="tools",
            kind=EventKind.TOOL_CALL_STARTED,
            payload={"name": "read_file", "arguments": {"file_path": deep_path, "offset": 1, "limit": 100}},
        )
    )

    assert action is not None
    phase, line = action
    assert phase == "tool_call"
    body = line[len(SUBAGENT_TOOL_CALL_MARKER) :]
    name, _, rest = body.partition("(")
    assert name == "read_file"
    arguments = json.loads(rest[:-1])
    assert arguments["offset"] == 1 and arguments["limit"] == 100
    # 值被截短(尾部 …)但仍是一个字符串,整行有界。
    assert arguments["file_path"].endswith("…")
    assert len(arguments["file_path"]) < len(deep_path)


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

    kill = by_name["subagent_kill"]
    assert kill.risk == RiskLevel.MANAGES_PROCESS
    assert kill.category == ToolCategory.SUBAGENT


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


# --- sync persistence -----------------------------------------------------


def _sync_ctx(run_id: str) -> ToolExecutionContext:
    return ToolExecutionContext(run_id=run_id, step_id="s", node_id="n", invocation_id="i", checkpoint_id="c")


async def _invoke_sync(provider, arguments=None):
    return await provider.invoke(
        SUBAGENT_TOOL_NAME,
        arguments or {"task": "t", "expected_output": "o", "task_summary": "s"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        _outcome(),
        _outcome(
            status="partial",
            answer="draft: partial findings",
            failure_reason="graph exceeded max_auto_steps=6",
            explored=("read_file(a.py)",),
        ),
        _outcome(status="timeout", answer="", failure_reason="wall-clock limit 600s"),
        _outcome(status="error", answer="", failure_reason="API key not configured"),
    ],
    ids=["completed", "partial", "timeout", "error"],
)
async def test_sync_persists_answer_for_all_outcomes(tmp_path, outcome):
    # 与后台 _finish 同语义:所有结局无条件落盘,文件内容与内联正文同源。
    store = SubagentOutputStore(tmp_path / "runs")
    provider = build_subagent_provider(_FakeExecutor(outcome), output_store=store)

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        result = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)

    [name] = store.list_names("run-sync")
    assert store.read_text("run-sync", name) == result.text
    persisted = result.output.persisted
    assert persisted is not None
    assert persisted.path == str(store.output_path("run-sync", name))
    assert persisted.uri == f"austere://subagent/{name}"
    assert persisted.chars == len(result.text)
    assert persisted.sha256 == ""


@pytest.mark.asyncio
async def test_sync_persist_sets_display_uri(tmp_path):
    store = SubagentOutputStore(tmp_path / "runs")
    provider = build_subagent_provider(_FakeExecutor(_outcome()), output_store=store)

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        result = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)

    meta = result.display_metadata["subagent"]
    assert meta["uri"] == result.output.persisted.uri
    # 成本键原样保留,uri 只是追加。
    assert meta["run_id"] == "sub-run-1"
    assert meta["usage"]["total_tokens"] == 120
    # resume 的 lost-subagent 扫描按 data["subagent_background"] 结构化识别
    # 后台 spawn,同步结果绝不携带该键。
    assert "subagent_background" not in result.data


@pytest.mark.asyncio
async def test_sync_persist_skips_without_context_or_empty_run_id(tmp_path):
    store = SubagentOutputStore(tmp_path / "runs")
    provider = build_subagent_provider(_FakeExecutor(_outcome()), output_store=store)

    # 无 tool execution context(直接嵌入/测试):对齐后台 empty-owner 跳过。
    no_context = await _invoke_sync(provider)
    assert no_context.output.persisted is None
    assert "uri" not in no_context.display_metadata["subagent"]

    token = set_tool_execution_context(_sync_ctx(""))
    try:
        empty_run = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)
    assert empty_run.output.persisted is None
    assert "uri" not in empty_run.display_metadata["subagent"]

    assert (tmp_path / "runs").exists() is False


@pytest.mark.asyncio
async def test_sync_without_store_is_byte_identical(tmp_path):
    provider = build_subagent_provider(_FakeExecutor(_outcome()))

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        result = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)

    assert result.status == "ok"
    assert result.text == "found it at core/paths.py:42"
    assert result.output.persisted is None
    assert "uri" not in result.display_metadata["subagent"]


@pytest.mark.asyncio
async def test_sync_persist_failure_degrades(tmp_path, caplog):
    class _FailingStore(SubagentOutputStore):
        def write_text(self, run_id, name, text):
            raise OSError("disk full")

    provider = build_subagent_provider(_FakeExecutor(_outcome()), output_store=_FailingStore(tmp_path / "runs"))

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        with caplog.at_level(logging.WARNING):
            result = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)

    # 落盘失败降级:结果照常内联返回,不挂 URI(stub 会引导重跑而不是指向
    # 一个不存在的文件)。
    assert result.status == "ok"
    assert result.text == "found it at core/paths.py:42"
    assert result.output.persisted is None
    assert "uri" not in result.display_metadata["subagent"]
    assert "failed to persist sync subagent answer" in caplog.text


@pytest.mark.asyncio
async def test_sync_executor_exception_folds_to_error_outcome_and_persists(tmp_path):
    # 对齐后台 _run:执行器抛异常折叠成 error 结局,走同一条落盘路径,
    # 文案与折叠前逐字节相同(_outcome_to_result 的 error 分支同源)。
    store = SubagentOutputStore(tmp_path / "runs")
    provider = build_subagent_provider(_FakeExecutor(exc=RuntimeError("provider exploded")), output_store=store)

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        result = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)

    assert result.status == "error"
    assert result.text.startswith("subagent failed before producing results: RuntimeError: provider exploded")
    assert "setting.json" in result.text
    assert result.error == "RuntimeError: provider exploded"
    assert result.data["status"] == "error"
    [name] = store.list_names("run-sync")
    assert store.read_text("run-sync", name) == result.text
    assert result.output.persisted.uri == f"austere://subagent/{name}"


@pytest.mark.asyncio
async def test_explicit_sync_flag_with_registry_persists_via_store(tmp_path):
    registry = _registry_for(tmp_path, _FakeExecutor(_outcome()))
    store = SubagentOutputStore(tmp_path / "runs")
    provider = build_subagent_provider(_FakeExecutor(_outcome()), registry=registry, output_store=store)

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        result = await _invoke_sync(
            provider, {"task": "t", "expected_output": "o", "task_summary": "s", "run_in_background": False}
        )
    finally:
        reset_tool_execution_context(token)

    assert registry.tasks == {}
    [name] = store.list_names("run-sync")
    assert result.output.persisted.uri == f"austere://subagent/{name}"


@pytest.mark.asyncio
async def test_background_spawn_result_carries_no_persisted(tmp_path):
    # spawn 确认不是答案:不得附加答案 URI 或进入 rollback-prune 语义。
    executor = _gated_executor()
    registry = _registry_for(tmp_path, executor)
    store = SubagentOutputStore(tmp_path / "runs")
    provider = build_subagent_provider(executor, registry=registry, output_store=store)

    token = set_tool_execution_context(_sync_ctx("run-sync"))
    try:
        result = await _invoke_sync(provider)
    finally:
        reset_tool_execution_context(token)

    try:
        assert result.data["subagent_background"]["task_id"]
        assert result.output.persisted is None
    finally:
        await registry.aclose()


def test_instruction_persists_flag_three_states():
    # persistence bullet 跟 store 走,不跟 registry 走(capability honesty:
    # 无 store 的 core 级嵌入不许诺持久化)。
    base = subagent_tool_instruction()
    assert "austere://subagent/" not in base.content

    sync_persisting = subagent_tool_instruction(persists=True)
    assert "Completed answers persist" in sync_persisting.content
    assert "run in the background" not in sync_persisting.content
    assert "subagent_kill" not in sync_persisting.content

    background_only = subagent_tool_instruction(background=True)
    assert "austere://subagent/" not in background_only.content

    both = subagent_tool_instruction(background=True, persists=True)
    assert both.content.count("Completed answers persist") == 1
    # 指引与实际能力对齐:文件名离开上下文后的定位手段(内容 grep)。
    assert "grep that namespace by content" in sync_persisting.content
    # bullet 顺序与拆分前一致:persistence 仍是最后一条。
    assert both.content.rstrip().endswith("locate it.")

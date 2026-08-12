from __future__ import annotations

import pytest

from austere.core.agents import build_react_graph
from austere.core.artifacts import Artifact
from austere.core.context.history_store import HistoryItemKind, HistoryStore
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.orchestration.engine import GraphEngine
from austere.core.runtime.event import EventKind
from austere.core.runtime.human import is_awaiting_human
from austere.core.runtime.run import Run
from austere.core.tools import ToolApprovalResult
from austere.core.tools.contracts.result import (
    ToolTerminationKind,
)
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import (
    PolicyDecision,
    PolicyRule,
    PolicySet,
)
from austere.core.tools.implementations.shell.bash_prefix_approval import BASH_APPROVAL_CANCEL_REASON
from austere.core.tools.providers import (
    RiskLevel,
)
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict, llm_text
from tests.helpers.tool_execution import _provider
from tests.helpers.tool_policies import _approval_policy, _writes_and_runs_policy


class ToolThenFinalLLM:
    def __init__(self, tool_name: str, args: str = '{"command": "run"}'):
        self.calls = 0
        self.tool_name = tool_name
        self.args = args
        self.messages_seen = []

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        self.messages_seen.append(messages)
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=self.tool_name)
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=self.args)
        else:
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class RawToolCallLLM:
    def __init__(self, tool_name: str, raw_args: str):
        self.calls = 0
        self.tool_name = tool_name
        self.raw_args = raw_args

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls > 1:
            yield StreamChunk(delta_type="text", text="done")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
            return
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name=self.tool_name)
        yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args=self.raw_args)
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class TwoToolThenFinalLLM:
    def __init__(self):
        self.calls = 0
        self.messages_seen = []

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        self.messages_seen.append(messages)
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="bash")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"command": "rm output.txt"}')
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="call_2")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"command": "after"}')
        else:
            assert any(message.role == "tool" and "Do not delete files" in llm_text(message) for message in messages)
            assert any(message.role == "tool" and "skipped" in llm_text(message) for message in messages)
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class PreflightErrorBatchLLM:
    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="edit")
            yield StreamChunk(
                delta_type="tool_call",
                tool_index=0,
                tool_args='{"file_path": "x.txt", "old_string": "missing", "new_string": "replacement"}',
            )
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="call_2")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"command": "after"}')
        else:
            assert any(message.role == "tool" and "File was not changed" in llm_text(message) for message in messages)
            assert any(message.role == "tool" and llm_text(message) == "after" for message in messages)
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_m2_approval_with_feedback_skips_remaining_tools_and_replans():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "clean files"}))
    approvals = []

    async def deny_with_feedback(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(
            approved=False,
            feedback="Do not delete files; list candidates first.",
            continue_batch=False,
            continue_graph=True,
        )

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny_with_feedback)
    run = Run(id="run_m2_feedback", history=history)
    events = []

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(TwoToolThenFinalLLM()), executor),
        run,
        on_event=events.append,
    )

    assert [approval.tool_name for approval in approvals] == ["bash"]
    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert run.state.steps[-2].output.text == "replanned"
    tool_observations = run.state.steps[2].output.tool_observations
    assert tool_observations[0].result.status == "denied"
    assert "Do not delete files" in tool_observations[0].result.text
    assert tool_observations[1].result.termination is not None
    assert tool_observations[1].result.termination.kind == ToolTerminationKind.SKIPPED_AFTER_DENIAL
    assert EventKind.APPROVAL_REQUIRED in {event.kind for event in events}
    assert EventKind.POLICY_DECIDED in {event.kind for event in events}
    assert EventKind.TOOL_DENIED in {event.kind for event in events}


@pytest.mark.asyncio
async def test_m2_approval_required_event_is_emitted_before_approval_callback():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    events = []
    seen_before_callback = {}

    def deny(_invocation):
        seen_before_callback["approval_required"] = EventKind.APPROVAL_REQUIRED in {event.kind for event in events}
        return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny)
    run = Run(id="run_m2_event_timing", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
        on_event=events.append,
    )

    assert seen_before_callback == {"approval_required": True}


@pytest.mark.asyncio
async def test_m2_preflight_invalid_returns_error_observation_without_stopping_batch():
    from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview

    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "edit then continue"}))
    approvals = []
    provider = LocalToolProvider()

    def edit_tool(file_path, old_string, new_string, replace_all=False):
        raise AssertionError("preflight invalid edit must not invoke provider")

    provider.register(
        "edit",
        "Edit a file.",
        {
            "type": "object",
            "properties": {
                "file_path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["file_path", "old_string", "new_string"],
        },
        edit_tool,
        risk=RiskLevel.WRITES_FS,
        preflight=lambda file_path, old_string, new_string, replace_all=False: ToolPreflight(
            tool="edit",
            status="invalid",
            preview=ToolPreview(tool="edit", path=file_path, kind="error", error="expected 1 replacement(s), found 0"),
            message=(
                "Error: update_file could not apply because "
                "old_string not found in file (0 matches). "
                "File was not changed."
            ),
        ),
    )
    provider.register(
        "echo",
        "Echo text.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
        lambda command: command,
    )
    executor = ToolExecutor(
        provider,
        policy=_writes_and_runs_policy(),
        approval_callback=lambda inv: approvals.append(inv) or False,
    )
    run = Run(id="run_m2_preflight_error", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(PreflightErrorBatchLLM()), executor),
        run,
    )

    observations = run.state.steps[2].output.tool_observations
    assert [observation.result.status for observation in observations] == ["error", "ok"]
    assert "File was not changed" in observations[0].result.text
    assert "old_string not found" in observations[0].result.text
    assert observations[1].result.text == "after"
    assert approvals == []
    assert run.state.current_node == "human"


@pytest.mark.asyncio
async def test_m2_approval_denial_without_feedback_stops_graph_after_tool_node():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=lambda _inv: False)
    run = Run(id="run_m2_stop", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert run.state.done is True
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools"]
    observation = run.state.steps[-1].output.tool_observations[0]
    assert observation.result.status == "denied"
    assert observation.result.text == "User denied execution of tool 'bash'."


@pytest.mark.asyncio
async def test_m2_approval_feedback_does_not_force_graph_to_continue():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))

    def deny_with_feedback_and_stop(_invocation):
        return ToolApprovalResult(
            approved=False,
            feedback="Explain this to the user.",
            continue_batch=False,
            continue_graph=False,
        )

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny_with_feedback_and_stop)
    run = Run(id="run_m2_stop_with_feedback", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools"]
    observation = run.state.steps[-1].output.tool_observations[0]
    assert "Explain this to the user" in observation.result.text


class DenyContinueBatchLLM:
    def __init__(self):
        self.calls = 0

    async def generate_stream(self, messages, tools=None):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_id="call_1")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_name="bash")
            yield StreamChunk(delta_type="tool_call", tool_index=0, tool_args='{"command": "rm output.txt"}')
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_id="call_2")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_name="echo")
            yield StreamChunk(delta_type="tool_call", tool_index=1, tool_args='{"command": "after"}')
        else:
            assert any(message.role == "tool" and "no approval channel" in llm_text(message) for message in messages)
            assert any(message.role == "tool" and llm_text(message) == "after" for message in messages)
            yield StreamChunk(delta_type="text", text="replanned")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.mark.asyncio
async def test_m2_approval_denial_with_continue_batch_runs_siblings_and_graph():
    # The headless deny-continue shape (approved=False, continue_batch=True,
    # continue_graph=True): the denial lands as an observation, the batch
    # siblings still execute, and the graph keeps running to the next llm
    # round instead of stopping.
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "clean files"}))
    approvals = []

    async def deny_and_continue(invocation):
        approvals.append(invocation)
        return ToolApprovalResult(
            approved=False,
            reason="no approval channel",
            continue_batch=True,
            continue_graph=True,
        )

    executor = ToolExecutor(_provider(), policy=_approval_policy(), approval_callback=deny_and_continue)
    run = Run(id="run_m2_deny_continue", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(DenyContinueBatchLLM()), executor),
        run,
    )

    assert [approval.tool_name for approval in approvals] == ["bash"]
    tool_observations = run.state.steps[2].output.tool_observations
    assert [observation.result.status for observation in tool_observations] == ["denied", "ok"]
    assert "no approval channel" in tool_observations[0].result.text
    assert tool_observations[1].result.text == "after"
    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert run.state.steps[-2].output.text == "replanned"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "policy"),
    [
        ("bash", _approval_policy()),
        (
            "echo",
            PolicySet(
                [
                    PolicyRule(
                        decision=PolicyDecision.REQUIRE_APPROVAL,
                        tool_names=frozenset({"echo"}),
                        reason="echo approval",
                        name="echo_approval",
                    )
                ]
            ),
        ),
    ],
)
async def test_m2_tool_approval_cancel_routes_directly_to_human(tool_name, policy):
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    llm = ToolThenFinalLLM(tool_name)

    def cancel_to_human(_invocation):
        return ToolApprovalResult(
            approved=False,
            reason=BASH_APPROVAL_CANCEL_REASON,
            continue_batch=False,
            continue_graph=True,
        )

    executor = ToolExecutor(_provider(), policy=policy, approval_callback=cancel_to_human)
    run = Run(id="run_m2_cancel_to_human", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
    )

    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools", "human"]
    assert llm.calls == 1
    observation = run.state.steps[2].output.tool_observations[0]
    assert observation.result.status == "denied"
    assert BASH_APPROVAL_CANCEL_REASON in observation.result.text


@pytest.mark.asyncio
async def test_m2_policy_deny_does_not_request_approval_and_replans():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    approvals = []
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"bash"}),
                reason="blocked by policy",
            )
        ]
    )
    executor = ToolExecutor(_provider(), policy=policy, approval_callback=lambda inv: approvals.append(inv) or True)
    run = Run(id="run_m2_policy_deny", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert approvals == []
    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert run.state.steps[-2].output.text == "replanned"
    observation = run.state.steps[2].output.tool_observations[0]
    assert observation.result.status == "denied"


@pytest.mark.asyncio
async def test_m2_policy_deny_can_stop_graph():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "run command"}))
    policy = PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.DENY,
                tool_names=frozenset({"bash"}),
                reason="hard block",
                continue_graph=False,
            )
        ]
    )
    executor = ToolExecutor(_provider(), policy=policy)
    run = Run(id="run_m2_policy_stop", history=history)

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(ToolThenFinalLLM("bash")), executor),
        run,
    )

    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "tools"]


@pytest.mark.asyncio
async def test_m2_invalid_json_tool_call_emits_failure_event():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "bad args"}))
    executor = ToolExecutor(_provider())
    run = Run(id="run_m2_bad_json", history=history)
    events = []

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(RawToolCallLLM("echo", "{bad json")), executor),
        run,
        on_event=events.append,
    )

    assert EventKind.TOOL_INVOCATION_FAILED in {event.kind for event in events}
    assert EventKind.TOOL_CALL_COMPLETED in {event.kind for event in events}
    observation = run.state.steps[2].output.tool_observations[0]
    assert observation.result.status == "error"
    assert "Invalid JSON" in observation.result.text


@pytest.mark.asyncio
async def test_m2_tool_artifacts_are_stored_and_projected_as_summaries():
    history = HistoryStore()
    history.append_message(llm_from_dict({"role": "user", "content": "make artifact"}))
    provider = LocalToolProvider()
    artifact = Artifact(name="report.txt", mime_type="text/plain", uri="/tmp/report.txt")
    provider.register(
        "make_artifact",
        "Create an artifact.",
        {"type": "object", "properties": {}, "required": []},
        lambda: artifact,
    )
    executor = ToolExecutor(provider)
    llm = ToolThenFinalLLM("make_artifact", "{}")
    run = Run(id="run_m2_artifact", history=history)
    events = []

    await GraphEngine(max_auto_steps=10).run(
        build_react_graph(SingleModelRouter(llm), executor),
        run,
        on_event=events.append,
    )

    artifact_items = list(history.items(kind=HistoryItemKind.ARTIFACT))
    tool_items = list(history.items(kind=HistoryItemKind.TOOL_RESULT))
    assert len(artifact_items) == 1
    assert artifact_items[0].content == artifact.to_ref()
    assert tool_items[-1].content.result.artifacts == [artifact.to_ref()]
    assert not hasattr(tool_items[-1].content.result.artifacts[0], "content")
    assert run.artifacts.get(artifact.id) == artifact
    projected_tool_result = llm_text(llm.messages_seen[-1][-1])
    assert "Artifacts:" in projected_tool_result
    assert "report.txt" in projected_tool_result
    event_kinds = [event.kind for event in events]
    assert EventKind.POLICY_DECIDED in event_kinds
    assert EventKind.TOOL_INVOCATION_STARTED in event_kinds
    assert EventKind.TOOL_INVOCATION_COMPLETED in event_kinds

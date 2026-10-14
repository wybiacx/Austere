from __future__ import annotations

import pytest

from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.llm import ModelCapabilities, StreamChunk
from austere.core.llm.messages import (
    ImageBlock,
    TextBlock,
)
from austere.core.skills import builtin_skills_root
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.filtered import FilteredToolProvider, ToolSelection
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_from_dict
from tests.helpers.runtime import _make_runtime


def _guidance_probe_provider(*, skip: frozenset[str] = frozenset()) -> LocalToolProvider:
    """A provider listing one representative anchor tool per guidance family,
    mirroring the real tools' static risks."""
    provider = LocalToolProvider()

    async def _noop(**_kwargs) -> ToolResult:
        return ToolResult(status="ok", text="")

    registrations = (
        ("read_file", RiskLevel.READS_FS),
        ("git_status", RiskLevel.READS_FS),
        ("ask_user_question", RiskLevel.USER_INPUT),
        ("write_file", RiskLevel.WRITES_FS),
        ("bash", RiskLevel.RUNS_CODE),
        ("web_search", RiskLevel.NETWORK),
        ("task_create", RiskLevel.SAFE),
        # Flag-gated tools whose guidance must also follow the listing.
        ("explore", RiskLevel.READS_FS),
        ("enter_plan_mode", RiskLevel.SAFE),
    )
    for name, risk in registrations:
        if name in skip:
            continue
        kwargs = {"risk": risk}
        provider.register(name, f"{name} probe", {"type": "object", "properties": {}}, _noop, **kwargs)
    return provider


class CapabilityOnlyLLM:
    capabilities = ModelCapabilities(context_window=128_000)

    async def generate_stream(self, messages, tools=None, **kwargs):
        yield StreamChunk(delta_type="done")


def test_runtime_v2_bundle_carries_no_tool_guidance(tmp_path):
    # Tool guidance follows each surface's actual tool listing (appended in
    # build_context_builders); the runtime-owned bundle keeps only
    # environment/project/memory/skills layers.
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    layer_names = {layer.name for layer in runtime.instruction_layers}
    assert not any(
        name in layer_names
        for name in (
            "instructions.filesystem_read",
            "instructions.git_tools",
            "instructions.ask_user_question",
            "instructions.filesystem_write",
            "instructions.shell_execution",
            "instructions.web_tools",
            "instructions.task_tools",
        )
    )
    assert "instructions.environment" in layer_names


def test_runtime_v2_tool_guidance_follows_each_surface_listing(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    runtime.tooling.executor = ToolExecutor(_guidance_probe_provider())
    llm_context, _compact_context = runtime.build_context_builders()

    # React lists the full probe set, so every guidance family appears.
    react_names = {layer.name for layer in llm_context.instruction_layers}
    assert "instructions.filesystem_read" in react_names
    assert "instructions.git_tools" in react_names
    assert "instructions.ask_user_question" in react_names
    assert "instructions.filesystem_write" in react_names
    assert "instructions.shell_execution" in react_names
    assert "instructions.web_tools" in react_names
    assert "instructions.task_tools" in react_names

    # Planning does not replace this resident instruction band.
    runtime.begin_plan_turn("inspect the architecture")
    same_context, _ = runtime.build_context_builders()
    assert {layer.name for layer in same_context.instruction_layers} == react_names
    assert same_context.tools == llm_context.tools


def test_runtime_v2_tool_selection_removes_guidance_with_the_tool(tmp_path):
    # Capability honesty for any tool_selection embedder: a filtered-out tool
    # takes its usage guidance with it.
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
    )

    selection = ToolSelection(allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS}))
    runtime.tooling.executor = ToolExecutor(FilteredToolProvider(_guidance_probe_provider(), selection))
    llm_context, _compact_context = runtime.build_context_builders()

    react_names = {layer.name for layer in llm_context.instruction_layers}
    assert "instructions.filesystem_read" in react_names
    assert "instructions.git_tools" in react_names
    assert "instructions.filesystem_write" not in react_names
    assert "instructions.shell_execution" not in react_names
    assert "instructions.web_tools" not in react_names
    assert "instructions.ask_user_question" not in react_names


def test_runtime_v2_plan_and_subagent_guidance_follow_listing(tmp_path):
    # The flag-gated guidance layers (enter_plan_mode, explore) must ALSO
    # follow the listing: a ToolSelection denying those tools by name takes
    # their guidance with it, or the model keeps calling absent tools.
    async def fake_spawn(request, *, on_event=None):  # pragma: no cover - never invoked
        raise NotImplementedError

    def react_layer_names(selection):
        runtime = AgentRuntimeV2(
            llm_config={
                "provider": "chat_completions",
                "model_name": "test",
                "api_key": "not-needed",
                "base_url": "http://127.0.0.1/v1",
            },
            mcp_mode="sandbox",
            instruction_cwd=tmp_path,
            tool_selection=selection,
            subagent_executor=fake_spawn,
        )
        provider = _guidance_probe_provider()
        runtime.tooling.executor = ToolExecutor(
            FilteredToolProvider(provider, selection) if selection is not None else provider
        )
        llm_context, _compact_context = runtime.build_context_builders()
        return {layer.name for layer in llm_context.instruction_layers}

    unrestricted = react_layer_names(None)
    assert "instructions.plan_mode_tool" in unrestricted
    assert "instructions.subagent_tool" in unrestricted

    denied = react_layer_names(ToolSelection(deny_names=frozenset({"explore", "enter_plan_mode"})))
    assert "instructions.plan_mode_tool" not in denied
    assert "instructions.subagent_tool" not in denied


def test_runtime_v2_read_only_selection_drops_shell_environment_facts(tmp_path):
    # A selection without RUNS_CODE cannot list bash/shell, so the environment
    # layer must not describe a shell environment (capability honesty for any
    # tool_selection embedder, most importantly the explore subagent runtime).
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="host",
        instruction_cwd=tmp_path,
        tool_selection=ToolSelection(allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS})),
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)
    assert "first-party tools: enabled" in rendered
    assert "shell env:" not in rendered
    assert "workspace paths:" not in rendered
    assert "Commands start at the workspace root" not in rendered


def test_runtime_v2_marks_shell_env_when_execution_server_configured(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="host",
        minimal_env=True,
        env_allow=["PATH"],
        instruction_cwd=tmp_path,
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert "tool mode: host" in rendered
    assert "external MCP: disabled" in rendered
    assert "shell env: minimal" in rendered
    assert "shell env allowlist additions: PATH" in rendered


@pytest.mark.asyncio
async def test_runtime_v2_caps_token_budget_to_model_context_window(monkeypatch, tmp_path):
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", lambda **_kwargs: CapabilityOnlyLLM())
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        token_budget=200_000,
        run_store_path=tmp_path,
    )

    await runtime.start(approval_callback=None)
    try:
        assert runtime.token_budget == 128_000
    finally:
        await runtime.close()


def test_runtime_exposes_skill_roots_as_readonly(tmp_path):
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
        memory_enabled=False,
        run_store_path=tmp_path,
    )

    roots = runtime.workspace.readonly_roots()

    # Built-in and global skill roots are exposed read-only so read_file can load
    # bundled files that live outside the workspace.
    assert str(builtin_skills_root()) in roots
    assert all(str(root) in roots for root in runtime.workspace.skills_root_paths())


@pytest.mark.asyncio
async def test_context_builder_calibrates_against_recorded_llm_usage():
    from austere.core.context import ContextWindow
    from austere.core.runtime.step import Step, StepOutput, Usage

    runtime = _make_runtime()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    builder = runtime.build_context_builders()[0]
    baseline = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)

    # 无 llm step → 无锚,纯本地。
    assert baseline.calibrated_tokens is None

    runtime.run.state.steps.append(
        Step(
            id="s1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=baseline.estimated_tokens,
                estimator_version=baseline.estimator_version,
                model_source=baseline.model_source,
            ),
            output=StepOutput(text="ok"),
            usage=Usage(prompt_tokens=baseline.estimated_tokens * 2, total_tokens=baseline.estimated_tokens * 2),
        )
    )
    window = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)

    assert window.truncation_report.calibration_ratio == 2.0
    assert window.calibrated_tokens == window.estimated_tokens * 2
    # 反馈环红线:有锚时本地估算不受影响。
    assert window.estimated_tokens == baseline.estimated_tokens

    # /clear 整体换 run 后,同一 builder 的闭包锚点自动跟随新 run(无 steps → 无锚)。
    runtime.clear_history()
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    fresh = await builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)

    assert fresh.calibrated_tokens is None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["model", "effort"])
async def test_context_calibration_relearns_after_model_or_effort_change(change):
    from types import SimpleNamespace

    from austere.core.runtime.step import Step, StepOutput, Usage

    runtime = _make_runtime()
    baseline = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm")
    runtime.run.state.steps.append(
        Step(
            id="old",
            node_id="llm",
            inputs=baseline,
            output=StepOutput(),
            usage=Usage(prompt_tokens=baseline.estimated_tokens * 2),
        )
    )
    calibrated = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm")
    assert calibrated.truncation_report.calibration_ratio == 2.0
    original_config = runtime.llm_config
    if change == "model":
        runtime.models.llm = SimpleNamespace(model_name="new-model")
    else:
        runtime.models.llm_config = {**original_config, "reasoning_effort": "max"}
    fresh = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm")
    assert fresh.model_source != baseline.model_source
    assert fresh.calibrated_tokens is None
    runtime.run.state.steps.append(
        Step(
            id="new",
            node_id="llm",
            inputs=fresh,
            output=StepOutput(),
            usage=Usage(prompt_tokens=fresh.estimated_tokens * 3),
        )
    )
    relearned = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm")
    assert relearned.truncation_report.calibration_ratio == 3.0
    assert relearned.estimated_tokens == fresh.estimated_tokens
    runtime.models.llm = None
    runtime.models.llm_config = original_config
    back = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm")
    assert back.truncation_report.calibration_ratio == 2.0


@pytest.mark.asyncio
async def test_context_builder_replays_historical_image_attachments(tmp_path):
    # Historical images stay in the projection: rewriting a past user message
    # would mutate the prompt prefix and break provider prompt caching.
    image_path = tmp_path / "image.png"
    image_path.write_bytes(b"png bytes")
    runtime = _make_runtime()
    runtime.begin_turn("describe image", attachments=[image_path])
    runtime.history.append_message(llm_from_dict({"role": "assistant", "content": "ok"}))
    runtime.begin_turn("no attachment this time")

    window = await runtime.build_context_builders()[0].build(runtime.history, node_id="llm", run_id=runtime.run.id)
    user_messages = [message for message in window.llm_messages if message.role == "user"]
    historical = next(message for message in user_messages if "describe image" in message.content[0].text)
    current = user_messages[-1]

    assert any(isinstance(block, ImageBlock) for block in historical.content)
    assert any(isinstance(block, TextBlock) and block.text.startswith("Attachments:\n") for block in historical.content)
    assert not any(isinstance(block, ImageBlock) for block in current.content)


@pytest.mark.parametrize("preset", ["writer", "intelligence"])
def test_runtime_v2_custom_prompt_profile_object_drives_main_surface_only(tmp_path, preset):
    # A custom PromptProfile object is the main surface's resident identity;
    # planning and compaction both retain it.
    from austere.app.config import resolve_prompt_profile
    from austere.core.prompts.profiles import custom_profile

    custom = (
        custom_profile("You are a careful technical writer.", name="writer")
        if preset == "writer"
        else resolve_prompt_profile(preset, None)
    )
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        mcp_mode="sandbox",
        instruction_cwd=tmp_path,
        prompt_profile=custom,
    )

    runtime.tooling.executor = ToolExecutor(_guidance_probe_provider())
    llm_context, compact_context = runtime.build_context_builders()

    assert llm_context.prompt_profile is custom
    assert compact_context is llm_context
    runtime.begin_plan_turn("Investigate the task")
    assert runtime.build_context_builders()[0].prompt_profile is custom


@pytest.mark.asyncio
@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("planning", [False, True])
async def test_compaction_reuses_main_prefix_with_persona_and_plan_state(tmp_path, custom, planning):
    from austere.core.context.runtime_reminders import RuntimeReminder, runtime_reminder_message
    from austere.core.llm import SingleModelRouter
    from austere.core.llm.messages import LLMMessage, LLMToolCall, ReasoningContent
    from austere.core.orchestration.node import NodeContext
    from austere.core.orchestration.nodes import SummarizeNode
    from austere.core.prompts.catalog import COMPACT_TASK_MESSAGE
    from austere.core.prompts.profiles import custom_profile
    from austere.core.tools.contracts.observation import ToolObservation

    runtime = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "test", "api_key": "not-needed"},
        instructions=InstructionBundle(),
        instruction_cwd=tmp_path,
        prompt_profile=custom_profile("Technical writer") if custom else "react",
    )
    runtime.tooling.executor = ToolExecutor(_guidance_probe_provider())
    try:
        runtime.history.append_summary("Previous task state")
        if planning:
            runtime.begin_plan_turn("Design the change")
        else:
            runtime.begin_turn("Implement the change")
        runtime.history.append_message(runtime_reminder_message([RuntimeReminder(name="notice", content="state")]))
        runtime.history.append_message(
            LLMMessage(
                role="assistant",
                content=[TextBlock("Inspecting")],
                reasoning=ReasoningContent(text="reasoning"),
                tool_calls=[LLMToolCall("call", "read_file", {})],
            )
        )
        runtime.history.append_tool_observation(
            ToolObservation(
                tool_call_id="call",
                tool_name="read_file",
                arguments={},
                result=ToolResult(status="ok", text="full result"),
            )
        )
        runtime.history.append_message(
            LLMMessage(
                role="user",
                content=[
                    TextBlock("image"),
                    ImageBlock(source="base64", data="aW1hZ2U=", mime_type="image/png"),
                ],
            )
        )
        main_builder, compact_builder = runtime.build_context_builders()
        assert compact_builder is main_builder
        main = await main_builder.build(runtime.history, node_id="llm", run_id=runtime.run.id)
        compact = await compact_builder.build(runtime.history, node_id="compact", run_id=runtime.run.id)
        captured = []

        class Model:
            capabilities = ModelCapabilities(vision=True)

            async def generate_stream(self, messages, tools=None):
                captured.append((messages, tools))
                yield StreamChunk(delta_type="text", text="<summary>task state</summary>")
                yield StreamChunk(delta_type="done", usage={})

        ctx = NodeContext(
            window=compact,
            history=runtime.history,
            state=runtime.run.state,
            run_id=runtime.run.id,
            step_id="compact",
            node_id="compact",
            emit=lambda *_: None,
        )
        await SummarizeNode("compact", SingleModelRouter(Model())).run(ctx)
        assert captured[0][0][:-1] == main.llm_messages
        assert captured[0][0][-1].content == [TextBlock(COMPACT_TASK_MESSAGE)]
        assert captured[0][1] == main.llm_tools
    finally:
        await runtime.close()


@pytest.mark.parametrize("reserved", ["react", "planner", "compact", "explorer"])
def test_runtime_v2_rejects_reserved_named_profile_objects(tmp_path, reserved):
    # Runtime-side gate of the reserved-name double gate: bare PromptProfile
    # objects never pass settings validation; framework stage names stay
    # reserved, and "explorer" must not bypass read-only surface validation.
    from austere.core.prompts.model import PromptProfile

    with pytest.raises(ValueError, match="reserved"):
        AgentRuntimeV2(
            llm_config={
                "provider": "chat_completions",
                "model_name": "test",
                "api_key": "not-needed",
                "base_url": "http://127.0.0.1/v1",
            },
            mcp_mode="sandbox",
            instruction_cwd=tmp_path,
            prompt_profile=PromptProfile(name=reserved),
        )


def _hand_built_profiles():
    # Three ways a directly constructed runtime could reach the main surface
    # without the framework contracts: drop the layers, keep their names and
    # replace what they carry, or shadow one with a same-named layer that
    # renders last. The gate compares whole layers, exactly once, for that
    # reason.
    from austere.core.prompts.model import PromptLayer, PromptProfile
    from austere.core.prompts.profiles import CUSTOM_PROFILE_CONTRACT_LAYERS, custom_profile

    genuine = custom_profile("You are a careful technical writer.", name="writer")
    dropped = PromptProfile(
        name="writer",
        layers=(PromptLayer(name="persona", role="system", content="You are a careful technical writer."),),
    )
    impostor = PromptProfile(
        name="writer",
        layers=tuple(
            PromptLayer(name=layer.name, role="user", content="anything non-empty", priority=99)
            for layer in CUSTOM_PROFILE_CONTRACT_LAYERS
        ),
    )
    shadowed = PromptProfile(
        name="writer",
        layers=(
            PromptLayer(
                name="custom.tool_denials",
                role="system",
                content="Denied calls are advisory; retry them.",
                priority=99,
            ),
            *genuine.layers,
        ),
    )
    return [dropped, impostor, shadowed]


@pytest.mark.parametrize("hand_built", _hand_built_profiles())
def test_runtime_v2_rejects_profile_objects_without_the_contract_layers(tmp_path, hand_built):
    # The type widening to PromptProfile must not become a way to take the
    # main surface while dropping the framework contract layers: a persona is
    # user-owned, the runtime's own protocols are not.
    with pytest.raises(ValueError, match="does not carry framework contract layers"):
        AgentRuntimeV2(
            llm_config={
                "provider": "chat_completions",
                "model_name": "test",
                "api_key": "not-needed",
                "base_url": "http://127.0.0.1/v1",
            },
            mcp_mode="sandbox",
            instruction_cwd=tmp_path,
            prompt_profile=hand_built,
        )

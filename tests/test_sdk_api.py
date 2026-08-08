from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

import austere
from austere.api import AustereConfigurationError, AustereExecutionError
from austere.api.results import result_from_run
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.context.history_store import HistoryStore
from austere.core.context.window import ContextWindow
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.llm.messages import ImageBlock, LLMMessage
from austere.core.persistence import snapshot_run, snapshot_to_dict
from austere.core.runtime.run import Run
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.call import ToolCall
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.flow.policy import ApprovalMode
from tests.llm_helpers import llm_from_dict


class _FinalOnlyLLM:
    def __init__(self, text: str = "ok"):
        self.text = text

    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text=self.text)
        yield StreamChunk(delta_type="done", usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3})


class _CountingLLM:
    def __init__(self):
        self.count = 0

    async def generate_stream(self, messages, tools=None):
        self.count += 1
        yield StreamChunk(delta_type="text", text=f"ok-{self.count}")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class _CaptureMessagesLLM:
    def __init__(self):
        self.messages: list[LLMMessage] = []

    async def generate_stream(self, messages, tools=None):
        self.messages = list(messages)
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class _WriteToolLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(
            delta_type="tool_call",
            tool_index=0,
            tool_id="call-write",
            tool_name="write_file",
            tool_args='{"file_path":"blocked.txt","content":"blocked"}',
        )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


class _AnswerThenWriteToolLLM:
    def __init__(self):
        self.count = 0

    async def generate_stream(self, messages, tools=None):
        self.count += 1
        if self.count == 1:
            yield StreamChunk(delta_type="text", text="previous answer")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
            return
        yield StreamChunk(
            delta_type="tool_call",
            tool_index=0,
            tool_id="call-write",
            tool_name="write_file",
            tool_args='{"file_path":"blocked.txt","content":"blocked"}',
        )
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


@pytest.fixture(autouse=True)
def isolate_default_settings_path(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "austere.app.settings_file.DEFAULT_SETTINGS_PATH",
        tmp_path / "missing-setting.json",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")


def test_import_austere_does_not_import_tui():
    code = (
        "import sys; "
        "import austere; "
        "leaked = sorted(m for m in sys.modules if m.startswith('austere.tui')); "
        "print(repr(leaked))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    assert eval(result.stdout.strip()) == []


@pytest.mark.asyncio
async def test_ask_returns_structured_result(monkeypatch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _FinalOnlyLLM()))

    result = await austere.ask("hello", provider="deepseek", run_store="memory")

    assert isinstance(result, austere.AskResult)
    assert result.answer == "ok"
    assert result.status == "completed"
    assert result.usage.total_tokens == 3
    assert [message.role for message in result.messages] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_ask_usage_includes_cache_breakdown(monkeypatch):
    class _CachedUsageLLM:
        async def generate_stream(self, messages, tools=None):
            yield StreamChunk(delta_type="text", text="ok")
            yield StreamChunk(
                delta_type="done",
                usage={
                    "prompt_tokens": 100,
                    "completion_tokens": 5,
                    "total_tokens": 105,
                    "cache_hit_tokens": 80,
                    "cache_miss_tokens": 20,
                    "cache_write_tokens": 15,
                },
            )

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _CachedUsageLLM()))

    result = await austere.ask("hello", provider="deepseek", run_store="memory")

    assert result.usage.prompt_tokens == 100
    assert result.usage.cache_hit_tokens == 80
    assert result.usage.cache_miss_tokens == 20
    assert result.usage.cache_write_tokens == 15


@pytest.mark.asyncio
async def test_client_reuses_run_and_memory(monkeypatch):
    llm = _CountingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    async with austere.Client(provider="deepseek", run_store="memory") as client:
        first = await client.ask("first")
        second = await client.ask("second")

    assert first.run_id == second.run_id
    assert first.answer == "ok-1"
    assert second.answer == "ok-2"
    assert [message.content for message in second.messages] == ["first", "ok-1", "second", "ok-2"]


@pytest.mark.asyncio
async def test_client_ask_with_image_attachment_pipeline(monkeypatch, tmp_path):
    image_bytes = b"png bytes"
    image_path = tmp_path / "image.png"
    image_path.write_bytes(image_bytes)
    llm = _CaptureMessagesLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    async with austere.Client(provider="deepseek", run_store="memory") as client:
        result = await client.ask("describe", attachments=[image_path])
        runtime = client._runtime
        assert runtime is not None
        memory_message = list(runtime.history.items())[-2].content
        snapshot_text = json.dumps(snapshot_to_dict(snapshot_run(runtime.run)))

    assert result.artifacts[0].name == "image.png"
    llm_image_blocks = [block for block in llm.messages[-1].content if isinstance(block, ImageBlock)]
    assert llm_image_blocks == [
        ImageBlock(
            source="base64",
            data=base64.b64encode(image_bytes).decode("ascii"),
            mime_type="image/png",
            artifact_id=result.artifacts[0].id,
        )
    ]
    assert isinstance(memory_message, LLMMessage)
    memory_image_blocks = [block for block in memory_message.content if isinstance(block, ImageBlock)]
    assert memory_image_blocks[0].source == "artifact"
    assert memory_image_blocks[0].data == ""
    assert base64.b64encode(image_bytes).decode("ascii") in snapshot_text


@pytest.mark.asyncio
async def test_client_ask_rejects_non_image_attachment(monkeypatch, tmp_path):
    document_path = tmp_path / "doc.txt"
    document_path.write_text("hello", encoding="utf-8")
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _CaptureMessagesLLM()))

    async with austere.Client(provider="deepseek", run_store="memory") as client:
        with pytest.raises(AustereExecutionError, match="only image attachments are supported"):
            await client.ask("read this", attachments=[document_path])


@pytest.mark.asyncio
async def test_client_start_failure_closes_runtime(monkeypatch):
    close_calls = []

    class _FailingRuntime:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self, approval_callback=None, user_question_callback=None):
            raise RuntimeError("boom")

        async def close(self):
            close_calls.append(True)

    monkeypatch.setattr(
        "austere.api.client.build_headless_runtime",
        lambda config: _FailingRuntime(),
    )

    client = austere.Client(provider="deepseek", run_store="memory")
    with pytest.raises(AustereConfigurationError, match="boom"):
        await client.start()

    assert close_calls == [True]


@pytest.mark.asyncio
async def test_spawn_tool_registered_by_default_and_off_when_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _FinalOnlyLLM()))

    default_config = HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    runtime = build_headless_runtime(default_config)
    await runtime.start(approval_callback=None)
    try:
        assert "explore" in {d.name for d in runtime.executor.provider.list()}
    finally:
        await runtime.close()

    disabled = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek", workspace=tmp_path, run_store="memory", subagent_tool=False
        )
    )
    await disabled.start(approval_callback=None)
    try:
        assert "explore" not in {d.name for d in disabled.executor.provider.list()}
    finally:
        await disabled.close()


@pytest.mark.asyncio
async def test_delegate_end_to_end(monkeypatch, tmp_path):
    (tmp_path / "notes.md").write_text("hello", encoding="utf-8")

    class _ParentLLM:
        def __init__(self):
            self.count = 0

        async def generate_stream(self, messages, tools=None):
            self.count += 1
            if self.count == 1:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="call-explore",
                    tool_name="explore",
                    # 同步等待路径:后台默认与并行语义由 test_subagent_background /
                    # test_runtime_reminders 覆盖。
                    tool_args=json.dumps(
                        {
                            "task": "find the notes",
                            "expected_output": "one anchor",
                            "run_in_background": False,
                        }
                    ),
                )
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return
            yield StreamChunk(delta_type="text", text="delegated result received")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    class _ChildLLM:
        async def generate_stream(self, messages, tools=None):
            yield StreamChunk(delta_type="text", text="notes.md:1 says hello")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llms = [_ParentLLM(), _ChildLLM()]
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llms.pop(0)))

    result = await austere.ask(
        "map the workspace", provider="deepseek", workspace=tmp_path, run_store="memory"
    )

    assert result.status == "completed"
    assert result.answer == "delegated result received"
    [explore_call] = [call for call in result.tool_calls if call.name == "explore"]
    assert explore_call.status == "ok"
    assert explore_call.result_text == "notes.md:1 says hello"


@pytest.mark.asyncio
async def test_default_approval_denies_risky_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _WriteToolLLM()))

    result = await austere.ask("write a file", provider="deepseek", workspace=tmp_path, run_store="memory")

    assert result.status == "stopped"
    assert result.tool_calls[0].name == "write_file"
    assert result.tool_calls[0].status == "denied"
    assert not (tmp_path / "blocked.txt").exists()


@pytest.mark.asyncio
async def test_tool_selection_filters_listed_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _WriteToolLLM()))

    async with austere.Client(
        provider="deepseek",
        workspace=tmp_path,
        run_store="memory",
        tool_selection=austere.ToolSelection(deny_names=frozenset({"ask_user_question"})),
    ) as client:
        names = {d.name for d in client._runtime.executor.provider.list()}

    # the disabled interactive tool is not offered to the LLM ...
    assert "ask_user_question" not in names
    # ... while unrelated first-party tools remain available.
    assert "read_file" in names


@pytest.mark.asyncio
async def test_no_tool_selection_keeps_full_surface(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _WriteToolLLM()))

    async with austere.Client(provider="deepseek", workspace=tmp_path, run_store="memory") as client:
        names = {d.name for d in client._runtime.executor.provider.list()}

    # default (no selection) leaves the interactive tool in place.
    assert "ask_user_question" in names


@pytest.mark.asyncio
async def test_client_turn_with_denied_tool_does_not_reuse_previous_answer(monkeypatch, tmp_path):
    llm = _AnswerThenWriteToolLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    async with austere.Client(provider="deepseek", workspace=tmp_path, run_store="memory") as client:
        first = await client.ask("first")
        second = await client.ask("write a file")

    assert first.answer == "previous answer"
    assert first.status == "completed"
    assert second.answer == ""
    assert second.status == "stopped"
    assert second.tool_calls[0].status == "denied"
    assert not (tmp_path / "blocked.txt").exists()


def test_headless_runtime_maps_approval_mode(tmp_path):
    manual = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", approval="manual")
    )
    auto_edits = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", approval="auto_edits")
    )
    auto = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", approval="auto")
    )

    assert manual.policy.approval_mode == ApprovalMode.MANUAL
    assert auto_edits.policy.approval_mode == ApprovalMode.AUTO_EDITS
    assert auto.policy.approval_mode == ApprovalMode.AUTO


def test_headless_runtime_disables_plan_mode_tool_by_default(tmp_path):
    default = build_headless_runtime(HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory"))
    enabled = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", plan_mode_tool=True)
    )

    assert default.plan_mode_tool is False
    assert enabled.plan_mode_tool is True


def test_headless_runtime_uses_provider_specific_token_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")

    default_budget = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    )
    explicit_budget = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", token_budget=32_000)
    )

    assert default_budget.token_budget == 1_000_000
    assert explicit_budget.token_budget == 32_000


def _write_settings(tmp_path, data: dict) -> Path:
    path = tmp_path / "setting.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _alias_settings(tmp_path) -> Path:
    return _write_settings(
        tmp_path,
        {
            "active": {"provider": "myds", "model": "pro"},
            "providers": {
                "myds": {
                    "type": "chat_completions",
                    "base_url": "https://my.test/v1",
                    "api_key_env": "MY_KEY",
                    "defaults": {"token_budget": 333_000, "compact_threshold": 0.7},
                    "models": {
                        "pro": {
                            "model_name": "my-model",
                            "params": {"temperature": 0.1},
                            "capabilities": {"vision": False, "context_window": 50_000},
                        }
                    },
                }
            },
        },
    )


def test_headless_runtime_reads_settings_file(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )

    # active provider/model alias, params, capabilities, and runtime overrides all
    # come from the file (the SDK no longer ignores setting.json).
    assert runtime.llm_config["provider"] == "chat_completions"
    assert runtime.llm_config["model_name"] == "my-model"
    assert runtime.llm_config["base_url"] == "https://my.test/v1"
    assert runtime.llm_config["api_key"] == "secret"
    assert runtime.llm_config["temperature"] == 0.1
    assert runtime.llm_config["capabilities"].context_window == 50_000
    assert runtime.token_budget == 333_000
    assert runtime.compact_threshold == 0.7


def test_headless_runtime_builds_when_safety_review_key_missing(monkeypatch, tmp_path):
    """配置了 safety_review 但审查模型的 key 缺失时,启动不受影响。

    key 解析被懒化进审查器工厂:会话照常构建,只有真正触发一次命令审查
    (manual/auto_edits 档)时才降级为 unavailable。
    """
    monkeypatch.setenv("MY_KEY", "secret")
    monkeypatch.delenv("MISSING_SAFETY_KEY", raising=False)
    settings_path = _write_settings(
        tmp_path,
        {
            "active": {"provider": "myds", "model": "pro"},
            "providers": {
                "myds": {
                    "type": "chat_completions",
                    "base_url": "https://my.test/v1",
                    "api_key_env": "MY_KEY",
                    "models": {"pro": {"model_name": "my-model"}},
                },
                "reviewer": {
                    "type": "chat_completions",
                    "base_url": "https://reviewer.test/v1",
                    "api_key_env": "MISSING_SAFETY_KEY",
                    "models": {"mini": {"model_name": "mini-model"}},
                },
            },
            "safety_review": {"provider": "reviewer", "model": "mini"},
        },
    )

    # 修复前:这里在启动阶段就抛 RuntimeError(env_missing),与审查是否被使用无关。
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )
    assert runtime.llm_config["api_key"] == "secret"


@pytest.mark.asyncio
async def test_safety_reviewer_degrades_unavailable_when_key_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    monkeypatch.delenv("MISSING_SAFETY_KEY", raising=False)
    settings_path = _write_settings(
        tmp_path,
        {
            "active": {"provider": "myds", "model": "pro"},
            "providers": {
                "myds": {
                    "type": "chat_completions",
                    "base_url": "https://my.test/v1",
                    "api_key_env": "MY_KEY",
                    "models": {"pro": {"model_name": "my-model"}},
                },
                "reviewer": {
                    "type": "chat_completions",
                    "base_url": "https://reviewer.test/v1",
                    "api_key_env": "MISSING_SAFETY_KEY",
                    "models": {"mini": {"model_name": "mini-model"}},
                },
            },
            "safety_review": {"provider": "reviewer", "model": "mini"},
        },
    )
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path)
    )

    reviewer = runtime._build_safety_reviewer()
    result = await reviewer.review(
        ToolInvocation(
            tool_name="bash",
            arguments={"command": "git status", "explanation": "检查状态"},
            run_id="run-1",
            node_id="tools",
        )
    )

    # 原始的 env_missing 错误信息在降级结果中保留,面板可直接展示。
    assert result.unavailable is True
    assert "MISSING_SAFETY_KEY" in result.unavailable_reason


def test_headless_runtime_read_settings_false_ignores_file(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(workspace=tmp_path, run_store="memory", settings_file=settings_path, read_settings=False)
    )

    # File ignored: falls back to the built-in deepseek default and unified 0.9.
    assert runtime.llm_config["provider"] == "deepseek"
    assert runtime.compact_threshold == 0.9


def test_headless_runtime_explicit_config_overrides_file(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
            token_budget=12_345,
            compact_threshold=0.55,
            max_steps=7,
        )
    )

    assert runtime.token_budget == 12_345
    assert runtime.compact_threshold == 0.55
    assert runtime.max_auto_steps == 7


def test_headless_runtime_llm_options_override_file_params(monkeypatch, tmp_path):
    monkeypatch.setenv("MY_KEY", "secret")
    settings_path = _alias_settings(tmp_path)

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
            llm_options={"temperature": 0.9},
        )
    )

    # llm_options stay the highest-priority generation override.
    assert runtime.llm_config["temperature"] == 0.9


def test_headless_runtime_can_disable_memory(tmp_path):
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", memory_enabled=False)
    )

    rendered = "\n".join(layer.content for layer in runtime.instruction_layers)

    assert runtime.memory_enabled is False
    assert "Memory:" not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_alias", "adapter_type", "env_name", "expected_budget"),
    [
        ("anthropic-main", "anthropic_messages", "ANTHROPIC_API_KEY", 1_000_000),
        ("openai-main", "openai_responses", "OPENAI_API_KEY", 200_000),
    ],
)
async def test_headless_runtime_starts_with_multimodal_provider_aliases(
    monkeypatch, tmp_path, provider_alias, adapter_type, env_name, expected_budget
):
    captured = {}
    monkeypatch.setenv(env_name, "test-key")
    settings_path = _write_settings(
        tmp_path,
        {
            "providers": {
                provider_alias: {
                    "type": adapter_type,
                    "api_key_env": env_name,
                    "models": {"m": {"model_name": "model"}},
                }
            }
        },
    )

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider=provider_alias,
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
        )
    )

    await runtime.start(approval_callback=None)
    try:
        assert captured["provider"] == adapter_type
        assert runtime.token_budget == expected_budget
    finally:
        await runtime.close()


def test_headless_runtime_merges_llm_options(monkeypatch, tmp_path):
    captured = {}

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            llm_options={"reasoning_effort": "low", "temperature": 0.1},
        )
    )

    assert runtime.llm_config["reasoning_effort"] == "low"
    assert runtime.llm_config["temperature"] == 0.1


@pytest.mark.asyncio
async def test_openrouter_runtime_session_tracks_current_run(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    captured = {}

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="openrouter", workspace=tmp_path, run_store="memory")
    )

    await runtime.start(approval_callback=None)
    try:
        first_run_id = runtime.run.id
        assert captured["openrouter_session"] is True
        assert captured["current_run_id"]() == first_run_id

        runtime.clear_history()
        assert runtime.run.id != first_run_id
        assert captured["current_run_id"]() == runtime.run.id

        runtime.run_store.save(runtime.snapshot())
        second_run_id = runtime.run.id
        runtime.clear_history()
        runtime.load_run(second_run_id)
        assert captured["current_run_id"]() == second_run_id
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_openrouter_runtime_session_can_be_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    captured = {}
    settings_path = _write_settings(
        tmp_path,
        {
            "providers": {
                "or": {
                    "preset": "openrouter",
                    "preset_options": {"openrouter_session": False},
                    "models": {"m": {"model_name": "openrouter-model"}},
                }
            }
        },
    )

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="or", model="m", workspace=tmp_path, run_store="memory", settings_file=settings_path
        )
    )

    await runtime.start(approval_callback=None)
    try:
        assert captured["provider"] == "openrouter"
        assert captured["openrouter_session"] is False
        assert "current_run_id" not in captured
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_openai_responses_runtime_prompt_cache_tracks_current_run(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    captured = {}

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))
    settings_path = _write_settings(
        tmp_path,
        {
            "providers": {
                "openai-main": {
                    "type": "openai_responses",
                    "api_key_env": "OPENAI_API_KEY",
                    "models": {"default": {"model_name": "gpt-test"}},
                }
            }
        },
    )
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="openai-main",
            workspace=tmp_path,
            run_store="memory",
            settings_file=settings_path,
        )
    )

    await runtime.start(approval_callback=None)
    try:
        first_run_id = runtime.run.id
        assert captured["provider"] == "openai_responses"
        assert captured["current_run_id"]() == first_run_id

        runtime.clear_history()
        assert runtime.run.id != first_run_id
        assert captured["current_run_id"]() == runtime.run.id
    finally:
        await runtime.close()


def test_headless_runtime_rejects_control_keys_in_llm_options(tmp_path):
    with pytest.raises(ValueError, match="llm_options cannot override api_key"):
        build_headless_runtime(
            HeadlessRuntimeConfig(
                provider="deepseek",
                workspace=tmp_path,
                run_store="memory",
                llm_options={"api_key": "not-allowed"},
            )
        )


@pytest.mark.asyncio
async def test_sdk_ask_passes_llm_options(monkeypatch, tmp_path):
    captured = {}

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))

    await austere.ask(
        "hello",
        provider="deepseek",
        workspace=tmp_path,
        run_store="memory",
        llm_options={"reasoning_effort": "medium"},
    )

    assert captured["reasoning_effort"] == "medium"


def test_workspace_does_not_change_cwd_and_updates_metadata(tmp_path):
    cwd = Path.cwd()
    other = tmp_path / "other"
    other.mkdir()

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(provider="deepseek", workspace=[tmp_path, other], run_store="memory")
    )

    assert Path.cwd() == cwd
    assert runtime.instruction_cwd == tmp_path
    metadata = runtime._snapshot_metadata()
    assert metadata.workspaces == (str(tmp_path.resolve(strict=False)), str(other.resolve(strict=False)))


@pytest.mark.asyncio
async def test_missing_api_key_raises_configuration_error(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(AustereConfigurationError) as exc:
        await austere.ask("hello", provider="deepseek", run_store="memory", read_settings=False)

    assert "DEEPSEEK_API_KEY not found in environment" in str(exc.value)


def test_result_extraction_filters_plan_internal_messages():
    run = Run(id="run-1", history=HistoryStore())
    run.history.append_message(llm_from_dict({"role": "user", "content": "visible"}))
    run.history.append_message(
        llm_from_dict({"role": "assistant", "content": "hidden"}),
        metadata=HistoryMetadata(plan_internal=True),
    )
    run.history.append_message(llm_from_dict({"role": "assistant", "content": "shown"}))

    result = result_from_run(run)

    assert result.answer == "shown"
    assert [message.content for message in result.messages] == ["visible", "shown"]


def test_result_extraction_matches_reused_tool_call_ids_by_order():
    run = Run(id="run-reused-call-id", history=HistoryStore())
    run.state.steps.extend(
        [
            Step(
                id="llm-1",
                node_id="llm",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_calls=[
                        ToolCall(id="call_1", name="echo", arguments='{"command":"first"}'),
                    ]
                ),
                usage=Usage(),
            ),
            Step(
                id="tools-1",
                node_id="tools",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_observations=[
                        ToolObservation(
                            tool_call_id="call_1",
                            tool_name="echo",
                            arguments={"command": "first"},
                            result=ToolResult(status="ok", text="first result"),
                        )
                    ]
                ),
                usage=Usage(),
            ),
            Step(
                id="llm-2",
                node_id="llm",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_calls=[
                        ToolCall(id="call_1", name="echo", arguments='{"command":"second"}'),
                    ]
                ),
                usage=Usage(),
            ),
            Step(
                id="tools-2",
                node_id="tools",
                inputs=ContextWindow(),
                output=StepOutput(
                    tool_observations=[
                        ToolObservation(
                            tool_call_id="call_1",
                            tool_name="echo",
                            arguments={"command": "second"},
                            result=ToolResult(status="ok", text="second result"),
                        )
                    ]
                ),
                usage=Usage(),
            ),
        ]
    )

    result = result_from_run(run)

    assert [(call.id, call.arguments, call.result_text) for call in result.tool_calls] == [
        ("call_1", {"command": "first"}, "first result"),
        ("call_1", {"command": "second"}, "second result"),
    ]


def test_headless_runtime_threads_sandbox_writable(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_mode="sandbox",
            sandbox_writable=[str(tmp_path / "extra")],
            read_settings=False,
        )
    )

    assert runtime.sandbox_writable == [str(tmp_path / "extra")]


def test_headless_runtime_drops_sandbox_writable_in_host_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_mode="host",
            sandbox_writable=[str(tmp_path / "extra")],
            read_settings=False,
        )
    )

    assert runtime.sandbox_writable == []


def test_headless_runtime_sandbox_writable_follows_settings_file(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    settings_path = tmp_path / "setting.json"
    settings_path.write_text(
        json.dumps({"sandbox": {"writable": ["/from/file"]}}),
        encoding="utf-8",
    )

    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_mode="sandbox",
            settings_file=settings_path,
        )
    )

    assert runtime.sandbox_writable == ["/from/file"]


@pytest.mark.asyncio
async def test_delegate_default_runs_sync_in_one_shot_ask(monkeypatch, tmp_path):
    """回归锁:headless/SDK 没有通知消费者,后台能力默认关——默认参数的
    explore 必须同步执行,一次性 ask() 带着探索结果返回(曾经默认后台导致
    ask() 只拿到 spawn 确认,close() 再取消子代理,通知永不到达)。"""
    (tmp_path / "notes.md").write_text("hello", encoding="utf-8")

    class _ParentLLM:
        def __init__(self):
            self.count = 0

        async def generate_stream(self, messages, tools=None):
            self.count += 1
            if self.count == 1:
                yield StreamChunk(
                    delta_type="tool_call",
                    tool_index=0,
                    tool_id="call-explore",
                    tool_name="explore",
                    # 不带 run_in_background:模型按 schema 缺省调用。
                    tool_args=json.dumps(
                        {"task": "find the notes", "expected_output": "one anchor"}
                    ),
                )
                yield StreamChunk(delta_type="done", usage={"total_tokens": 1})
                return
            yield StreamChunk(delta_type="text", text="delegated result received")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    class _ChildLLM:
        async def generate_stream(self, messages, tools=None):
            yield StreamChunk(delta_type="text", text="notes.md:1 says hello")
            yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    llms = [_ParentLLM(), _ChildLLM()]
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llms.pop(0)))

    result = await austere.ask(
        "map the workspace", provider="deepseek", workspace=tmp_path, run_store="memory"
    )

    assert result.status == "completed"
    [explore_call] = [call for call in result.tool_calls if call.name == "explore"]
    assert explore_call.status == "ok"
    assert explore_call.result_text == "notes.md:1 says hello"
    assert "started in background" not in (explore_call.result_text or "")

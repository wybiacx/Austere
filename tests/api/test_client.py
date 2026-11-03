from __future__ import annotations

import base64
import json

import pytest

import austere
from austere.api import AustereConfigurationError, AustereExecutionError
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.core.llm import LLMFactory, StreamChunk
from austere.core.llm.messages import ImageBlock, LLMMessage, llm_message_text
from austere.core.persistence import snapshot_run, snapshot_to_dict
from austere.core.prompts import AUSTERE_IDENTITY_PROMPT
from tests.helpers.sdk_api import _FinalOnlyLLM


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


@pytest.mark.asyncio
async def test_ask_returns_structured_result(monkeypatch):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _FinalOnlyLLM()))

    result = await austere.ask("hello", config=austere.ClientConfig(provider="deepseek", run_store="memory"))

    assert isinstance(result, austere.TurnResult)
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

    result = await austere.ask("hello", config=austere.ClientConfig(provider="deepseek", run_store="memory"))

    assert result.usage.prompt_tokens == 100
    assert result.usage.cache_hit_tokens == 80
    assert result.usage.cache_miss_tokens == 20
    assert result.usage.cache_write_tokens == 15


@pytest.mark.asyncio
async def test_client_reuses_run_and_memory(monkeypatch):
    llm = _CountingLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    async with austere.Client(config=austere.ClientConfig(provider="deepseek", run_store="memory")) as client:
        first = await client.ask("first")
        second = await client.ask("second")

    assert first.run_id == second.run_id
    assert first.answer == "ok-1"
    assert second.answer == "ok-2"
    assert [message.content for message in second.messages] == ["second", "ok-2"]


@pytest.mark.asyncio
async def test_client_ask_with_image_attachment_pipeline(monkeypatch, tmp_path):
    image_bytes = b"png bytes"
    image_path = tmp_path / "image.png"
    image_path.write_bytes(image_bytes)
    llm = _CaptureMessagesLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    async with austere.Client(config=austere.ClientConfig(provider="deepseek", run_store="memory")) as client:
        result = await client.ask("describe", attachments=[image_path])
        runtime = client._runtime
        assert runtime is not None
        # history: user (with image), time-context reminder, assistant answer.
        memory_message = list(runtime.history.items())[-3].content
        snapshot_text = json.dumps(snapshot_to_dict(snapshot_run(runtime.run)))

    assert result.artifacts[0].name == "image.png"
    assert "Current local time:" in llm_message_text(llm.messages[-1])
    llm_image_blocks = [block for block in llm.messages[-2].content if isinstance(block, ImageBlock)]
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

    async with austere.Client(config=austere.ClientConfig(provider="deepseek", run_store="memory")) as client:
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
        "austere.api.client.build_headless_runtime_with_selection",
        lambda config: (_FailingRuntime(), None),
    )

    client = austere.Client(config=austere.ClientConfig(provider="deepseek", run_store="memory"))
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
        HeadlessRuntimeConfig(provider="deepseek", workspace=tmp_path, run_store="memory", subagent_tool=False)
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
                            "task_summary": "find the notes",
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
        "map the workspace", config=austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    )

    assert result.status == "completed"
    assert result.answer == "delegated result received"
    [explore_call] = [call for call in result.tool_calls if call.name == "explore"]
    assert explore_call.status == "ok"
    assert explore_call.result_text == "notes.md:1 says hello"


@pytest.mark.asyncio
async def test_default_approval_denies_risky_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _WriteToolLLM()))

    result = await austere.ask(
        "write a file", config=austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    )

    assert result.status == "stopped"
    assert result.tool_calls[0].name == "write_file"
    assert result.tool_calls[0].status == "denied"
    assert not (tmp_path / "blocked.txt").exists()


@pytest.mark.asyncio
async def test_tool_selection_filters_listed_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _WriteToolLLM()))

    async with austere.Client(
        config=austere.ClientConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            tool_selection=austere.ToolSelection(deny_names=frozenset({"ask_user_question"})),
        )
    ) as client:
        names = {d.name for d in client._runtime.executor.provider.list()}

    # the disabled interactive tool is not offered to the LLM ...
    assert "ask_user_question" not in names
    # ... while unrelated first-party tools remain available.
    assert "read_file" in names


@pytest.mark.asyncio
async def test_no_tool_selection_keeps_full_surface(monkeypatch, tmp_path):
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _WriteToolLLM()))

    async with austere.Client(
        config=austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    ) as client:
        names = {d.name for d in client._runtime.executor.provider.list()}

    # default (no selection) leaves the interactive tool in place.
    assert "ask_user_question" in names


@pytest.mark.asyncio
async def test_client_turn_with_denied_tool_does_not_reuse_previous_answer(monkeypatch, tmp_path):
    llm = _AnswerThenWriteToolLLM()
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))

    async with austere.Client(
        config=austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    ) as client:
        first = await client.ask("first")
        second = await client.ask("write a file")

    assert first.answer == "previous answer"
    assert first.status == "completed"
    assert second.answer == ""
    assert second.status == "stopped"
    assert second.tool_calls[0].status == "denied"
    assert not (tmp_path / "blocked.txt").exists()


@pytest.mark.asyncio
async def test_sdk_ask_passes_llm_options(monkeypatch, tmp_path):
    captured = {}

    def fake_create_llm(**kwargs):
        captured.update(kwargs)
        return _FinalOnlyLLM()

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(fake_create_llm))

    await austere.ask(
        "hello",
        config=austere.ClientConfig(
            provider="deepseek", workspace=tmp_path, run_store="memory", llm_options={"reasoning_effort": "medium"}
        ),
    )

    assert captured["reasoning_effort"] == "medium"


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
                        {"task": "find the notes", "expected_output": "one anchor", "task_summary": "find the notes"}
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
        "map the workspace", config=austere.ClientConfig(provider="deepseek", workspace=tmp_path, run_store="memory")
    )

    assert result.status == "completed"
    [explore_call] = [call for call in result.tool_calls if call.name == "explore"]
    assert explore_call.status == "ok"
    assert explore_call.result_text == "notes.md:1 says hello"
    assert "started in background" not in (explore_call.result_text or "")


@pytest.mark.asyncio
async def test_sdk_ask_system_prompt_reaches_the_llm(monkeypatch, tmp_path):
    # The fixed Austere identity precedes the custom persona; the ask/Client
    # keyword must thread through HeadlessRuntimeConfig into the main surface's
    # rendered prompt without replacing that identity.
    captured_messages = []

    class _CapturingLLM(_FinalOnlyLLM):
        async def generate_stream(self, messages, tools=None):
            captured_messages.append(messages)
            async for chunk in super().generate_stream(messages, tools):
                yield chunk

    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: _CapturingLLM()))

    result = await austere.ask(
        "hello",
        config=austere.ClientConfig(
            provider="deepseek",
            workspace=tmp_path,
            run_store="memory",
            system_prompt="You are a careful technical writer.",
        ),
    )

    assert result.answer == "ok"
    first_message = captured_messages[0][0]
    assert first_message.role == "system"
    assert first_message.content[0].text.startswith(f"{AUSTERE_IDENTITY_PROMPT}\n\nYou are a careful technical writer.")


def test_client_threads_system_prompt_into_config(tmp_path):
    client = austere.Client(
        config=austere.ClientConfig(
            provider="deepseek", workspace=tmp_path, run_store="memory", system_prompt="You are a writer."
        )
    )

    assert client._config.system_prompt == "You are a writer."

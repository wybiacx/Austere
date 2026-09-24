from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from austere.app.config import resolve_web_fetch_llm_config
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.app.model_selection import ModelSelection
from austere.app.runtime import AgentRuntimeV2
from austere.app.runtime.assembly import create_web_reader_llm
from austere.app.session import AgentSession
from austere.app.settings_file import SettingsError, load_settings
from austere.core.resources.model import ResourceCapability
from austere.core.tools.contracts.invocation import ToolInvocation
from austere.core.tools.flow.journal import ToolInvocationRecord
from austere.core.tools.flow.policy import ApprovalMode
from austere.core.tools.implementations.web import reader as reader_module
from tests.helpers.settings_file import _write
from tests.helpers.web_fetch import FakeWebReader, _install_fake_web_fetch_client, _web_response


@pytest.mark.parametrize(
    "section",
    [
        "bad",
        {"provider": "unknown"},
        {"model": "tiny"},
        {"provider": "dedicated", "model": "missing"},
        {"timeout_seconds": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": float("inf")},
    ],
)
def test_web_fetch_invalid_settings(tmp_path, section):
    with pytest.raises(SettingsError):
        load_settings(
            _write(
                tmp_path,
                {
                    "providers": {
                        "dedicated": {"type": "chat_completions", "models": {"tiny": {"model_name": "tiny-model"}}}
                    },
                    "web_fetch": section,
                },
            )
        )


def test_headless_settings_resolve_dedicated_reader_without_new_sdk_fields(tmp_path):
    settings_path = _write(
        tmp_path,
        {
            "providers": {
                "local": {
                    "type": "chat_completions",
                    "api_key": "test-placeholder",
                    "base_url": "http://example.com/v1",
                    "models": {"main": {"model_name": "main-model"}, "reader": {"model_name": "reader-model"}},
                }
            },
            "active": {"provider": "local", "model": "main"},
            "web_fetch": {"provider": "local", "model": "reader", "timeout_seconds": 75},
        },
    )
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            settings_file=settings_path, workspace=tmp_path, memory_enabled=False, subagent_tool=False
        )
    )
    assert runtime.llm_config["model_name"] == "main-model"
    assert runtime.web_fetch_llm_config()["model_name"] == "reader-model"
    assert runtime.web_fetch_timeout == 75
    settings = load_settings(_write(tmp_path, {"web_fetch": {"timeout_seconds": 60}}))
    assert resolve_web_fetch_llm_config(settings) is None


@pytest.mark.parametrize("dedicated", [False, True])
def test_reader_factory_follows_new_model_only_when_unconfigured(tmp_path, monkeypatch, dedicated):
    created = []

    def create(**config):
        created.append(config)
        return FakeWebReader(model=config["model_name"])

    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", create)
    rt = AgentRuntimeV2(
        llm_config={"provider": "openai_responses", "model_name": "first"},
        mcp_workspace=[str(tmp_path)],
        memory_enabled=False,
        web_fetch_llm_config={"provider": "openai_responses", "model_name": "fixed"} if dedicated else None,
    )
    original_run = rt.run.id
    first = create_web_reader_llm(rt)
    rt.llm_config = {"provider": "openai_responses", "model_name": "second"}
    rt.clear_history()
    second = create_web_reader_llm(rt)
    assert first.model_name == ("fixed" if dedicated else "first")
    assert second.model_name == ("fixed" if dedicated else "second")
    assert created[0]["current_run_id"]() == original_run + ":web"
    assert created[1]["current_run_id"]() == rt.run.id + ":web"


@pytest.mark.asyncio
@pytest.mark.parametrize("long_answer", [False, True])
async def test_cached_query_through_executor_persists_answer_and_survives_rollback_resume(
    tmp_path, monkeypatch, long_answer
):
    requests = []
    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: (
            requests.append(url)
            or _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Saved fact")
        ),
    )
    answer = "The page reports a fact."
    if long_answer:
        answer = "A finding on the page.\n" * 5000 + "Final finding beyond the context limit."
    monkeypatch.setattr(
        "austere.app.runtime.LLMFactory.create_llm", lambda **kwargs: FakeWebReader(answer, window=200_000)
    )
    rt = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "main"},
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        memory_enabled=False,
        autosave=True,
    )
    rt.policy.approval_mode = ApprovalMode.AUTO
    await rt.start(None)
    rt.save_run()
    checkpoint = rt.create_run_checkpoint(kind="turn_start")
    invocation = ToolInvocation(
        tool_name="web_fetch",
        arguments={"query": "Read", "url": "https://example.com/"},
        run_id=rt.run.id,
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
    )
    record = ToolInvocationRecord(
        invocation_id="query_1",
        run_id=rt.run.id,
        step_id="step_1",
        node_id="tools",
        tool_call_id="call_1",
        batch_index=0,
        tool_name="web_fetch",
        arguments=invocation.arguments,
    )
    rt.tool_journal.record_planned(replace(record, created_at=checkpoint.created_at + 1))
    result = (await rt.executor.execute(invocation, invocation_id="query_1")).result
    assert result.status == "ok"
    assert result.output.persisted is not None
    answer_path = Path(result.output.persisted.path)
    full_answer = answer + "\n\nSource: https://example.com/"
    assert answer_path.read_text() == full_answer
    if long_answer:
        assert result.output.context_truncated
        assert "Final finding beyond the context limit." not in result.text
        assert result.text.endswith("Source: https://example.com/")
        assert len(result.text) < 51_000
        assert result.output.persisted.uri in result.text
        read_answer = await rt.provider.invoke(
            "read_file", {"file_path": result.output.persisted.uri, "offset": 5001, "limit": 4}
        )
        assert "Final finding beyond the context limit." in read_answer.text
        assert "Source: https://example.com/" in read_answer.text
    else:
        assert result.text == full_answer
        assert result.output.persisted.uri not in result.text
    source_uri = result.display_metadata["web_fetch"]["source_uri"]
    assert rt.resource_resolver.resolve(source_uri, ResourceCapability.READ_TEXT).path.read_text() == "Saved fact"
    assert rt.tool_journal.get("query_1").result.display_metadata == result.display_metadata
    assert rt.tool_journal.get("query_1").result.text == result.text
    read = await rt.provider.invoke("read_file", {"file_path": source_uri})
    assert read.status == "ok"
    assert "Saved fact" in read.text
    assert rt.rollback(checkpoint.checkpoint_id, restore_workspace=False).applied
    assert not answer_path.exists()
    assert rt.resource_resolver.resolve(source_uri, ResourceCapability.READ_TEXT).path.exists()
    second = await rt.provider.invoke("web_fetch", invocation.arguments)
    assert second.status == "ok"
    assert len(requests) == 1
    run_id = rt.run.id
    await rt.close()
    resumed = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "main"},
        mcp_workspace=[str(tmp_path)],
        run_store_path=tmp_path / "runs",
        memory_enabled=False,
        autosave=True,
    )
    resumed.load_run(run_id)
    await resumed.start(None)
    third = await resumed.provider.invoke("web_fetch", invocation.arguments)
    assert third.status == "ok"
    assert len(requests) == 1
    await resumed.close()


@pytest.mark.asyncio
async def test_runtime_query_pins_model_before_downloading(tmp_path, monkeypatch):
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    created = []
    retries = []
    retry_stream = reader_module.generate_stream_with_retries

    async def track_retries(stream, *, delays):
        retries.append(delays)
        async for chunk in retry_stream(stream, delays=delays):
            yield chunk

    def download(method, url, follow_redirects):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Fact")

    def create(**config):
        llm = FakeWebReader(model=config["model_name"], window=200_000)
        created.append(llm)
        return llm

    _install_fake_web_fetch_client(monkeypatch, download)
    monkeypatch.setattr(reader_module, "generate_stream_with_retries", track_retries)
    monkeypatch.setattr("austere.app.runtime.LLMFactory.create_llm", create)
    rt = AgentRuntimeV2(
        llm_config={"provider": "chat_completions", "model_name": "first"},
        mcp_workspace=[str(tmp_path)],
        memory_enabled=False,
        retry_delays=(0.01,),
    )
    await rt.start(None)
    pending = asyncio.create_task(rt.provider.invoke("web_fetch", {"query": "Read", "url": "https://example.com/"}))
    await asyncio.wait_for(entered.wait(), 3)
    rt.llm_config = {"provider": "chat_completions", "model_name": "second"}
    rt.retry_delays = (0.02, 0.03)
    release.set()
    result = await pending
    assert result.display_metadata["web_fetch"]["model"] == "first"
    assert retries == [(0.01,)]
    assert created[-1].closed
    assert not created[0].closed  # Main client remains owned by the runtime.
    next_result = await rt.provider.invoke("web_fetch", {"query": "Read again", "url": "https://example.com/"})
    assert next_result.display_metadata["web_fetch"]["model"] == "second"
    assert next_result.display_metadata["web_fetch"]["cache_hit"]
    assert retries == [(0.01,), (0.02, 0.03)]
    await rt.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("new_delays", [(0.02, 0.03), None])
async def test_web_reader_uses_retry_settings_after_model_switch(tmp_path, monkeypatch, new_delays):
    models = {"first": {"model_name": "first", "retry_delays": [0.01]}, "second": {"model_name": "second"}}
    if new_delays is not None:
        models["second"]["retry_delays"] = list(new_delays)
    settings = load_settings(
        _write(
            tmp_path,
            {
                "providers": {
                    "test": {
                        "type": "chat_completions",
                        "base_url": "https://example.invalid/v1",
                        "api_key": "test-placeholder",
                        "models": models,
                    }
                }
            },
        )
    )
    selection = ModelSelection(settings=settings, provider="test", model="first")
    initial = selection.resolve(selection.current)
    rt = AgentRuntimeV2(
        llm_config=initial.config,
        retry_delays=initial.retry_delays,
        mcp_workspace=[str(tmp_path)],
        memory_enabled=False,
    )
    retries, downloads = [], []
    retry_stream = reader_module.generate_stream_with_retries

    async def track_retries(stream, *, delays):
        retries.append(delays)
        async for chunk in retry_stream(stream, delays=delays):
            yield chunk

    _install_fake_web_fetch_client(
        monkeypatch,
        lambda method, url, follow_redirects: (
            downloads.append(url) or _web_response(method, url, headers={"content-type": "text/plain"}, content=b"Fact")
        ),
    )
    monkeypatch.setattr(reader_module, "generate_stream_with_retries", track_retries)
    monkeypatch.setattr(
        "austere.app.runtime.LLMFactory.create_llm",
        lambda **config: FakeWebReader(model=config["model_name"], window=200_000),
    )
    await rt.start(None)
    provider, executor = rt.provider, rt.executor
    session = AgentSession(rt, model="first", model_selection=selection)
    try:
        first = await rt.provider.invoke("web_fetch", {"query": "Read", "url": "https://example.com/"})
        assert first.status == "ok"
        switched = await session.set_model("test", "second")
        assert switched.status == "ok"
        assert rt.retry_delays == new_delays
        second = await rt.provider.invoke("web_fetch", {"query": "Read again", "url": "https://example.com/"})
        assert second.status == "ok"
        assert second.display_metadata["web_fetch"]["model"] == "second"
        assert second.display_metadata["web_fetch"]["cache_hit"]
        assert (rt.provider, rt.executor) == (provider, executor)
        assert downloads == ["https://example.com/"]
        assert retries == [(0.01,), new_delays]
    finally:
        await rt.close()

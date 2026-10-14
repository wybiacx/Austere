from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from austere.app.model_selection import ModelSelection
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.app.settings_file import ModelEntry, ProviderEntry, Settings
from austere.core.instructions import InstructionBundle
from austere.core.llm import LLMFactory, SingleModelRouter
from austere.core.persistence import InMemoryRunStore
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider

_PROVIDERS = ("chat_completions", "deepseek", "openrouter", "openai_responses", "anthropic_messages")


def _session(tmp_path, provider):
    preset = provider if provider in {"deepseek", "openrouter"} else None
    settings = Settings(
        providers={
            "service": ProviderEntry(
                alias="service",
                type="chat_completions" if preset else provider,
                preset=preset,
                api_key="test-only",
                base_url="https://example.invalid/v1",
                models={name: ModelEntry(alias=name, model_name=name) for name in ("first", "second")},
            )
        }
    )
    selection = ModelSelection(settings=settings, provider="service", model="first")
    initial = selection.resolve(selection.current)
    rt = AgentRuntimeV2(
        llm_config=initial.config,
        model_provider_alias="service",
        token_budget=initial.token_budget,
        instructions=InstructionBundle(),
        memory_enabled=False,
        skills_enabled=False,
        run_store=InMemoryRunStore(),
        run_store_path=tmp_path,
    )
    # Real adapters and SDK clients; this test never generates or sends a request.
    rt.models.llm = LLMFactory.create_llm(**initial.config)
    rt.models.router = SingleModelRouter(rt.models.llm)
    rt.tooling.provider = LocalToolProvider()
    rt.tooling.executor = ToolExecutor(rt.provider, policy=rt.policy)
    return AgentSession(rt, model="first", reasoning=initial.reasoning, model_selection=selection)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", _PROVIDERS)
async def test_switch_awaits_real_sdk_client_close(tmp_path, monkeypatch, provider):
    session = _session(tmp_path, provider)
    rt = session.runtime
    old = rt.models.llm
    original_close = old.client.close
    close_spy = AsyncMock(wraps=original_close)
    monkeypatch.setattr(old.client, "close", close_spy)
    try:
        result = await session.set_model("service", "second")
        assert result.status == "ok" and result.view.code == "changed"
        close_spy.assert_awaited_once_with()
        assert old.client.is_closed()
        assert rt.models.retired == []
        assert not rt.models.llm.client.is_closed()
        await rt.close()
        assert rt.models.llm.client.is_closed()
        close_spy.assert_awaited_once_with()
    finally:
        await original_close()
        await rt.models.llm.client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", _PROVIDERS)
async def test_real_adapter_close_failure_is_retained_and_retried_on_shutdown(tmp_path, monkeypatch, provider):
    session = _session(tmp_path, provider)
    rt = session.runtime
    old = rt.models.llm
    original_close = old.client.close
    attempts = 0

    async def fail_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("close failed")
        await original_close()

    monkeypatch.setattr(old.client, "close", fail_once)
    try:
        result = await session.set_model("service", "second")
        assert result.status == "ok" and result.view.code == "cleanup_warning"
        assert rt.models.retired == [old]
        assert not old.client.is_closed()
        assert session.model == "second"
        await rt.close()
        assert attempts == 2
        assert old.client.is_closed() and rt.models.llm.client.is_closed()
        assert rt.models.retired == []
    finally:
        await original_close()
        await rt.models.llm.client.close()

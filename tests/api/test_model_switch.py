from __future__ import annotations

import asyncio
import json

import pytest

import austere
from austere.core.llm import LLMFactory, StreamChunk


class _LLM:
    def __init__(self, gate: asyncio.Event | None = None, **config):
        self.config = config
        self.gate = gate
        self.entered = asyncio.Event()

    async def generate_stream(self, messages, tools=None, **kwargs):
        if self.gate is not None:
            self.entered.set()
            await self.gate.wait()
        yield StreamChunk(delta_type="text", text=f"answer from {self.config['model_name']}")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})

    async def close(self):
        pass


class _Factory:
    def __init__(self, gate: asyncio.Event | None = None):
        self.created: list[_LLM] = []
        self.gate = gate

    def __call__(self, **config):
        llm = _LLM(self.gate, **config)
        self.created.append(llm)
        return llm


def _install(monkeypatch, gate: asyncio.Event | None = None) -> _Factory:
    factory = _Factory(gate)
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(factory))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    return factory


def _config(tmp_path, **overrides):
    values = {"provider": "deepseek", "workspace": tmp_path, "run_store": "memory", "read_settings": False}
    return austere.ClientConfig(**{**values, **overrides})


def _catalog_config(tmp_path):
    path = tmp_path / "setting.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "ds": {
                        "preset": "deepseek",
                        "api_key": "test-only",
                        "models": {
                            "pro": {"model_name": "deepseek-v4-pro"},
                            "small": {"model_name": "deepseek-v4-flash", "token_budget": 4000},
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return _config(tmp_path, provider="ds", read_settings=True, settings_file=path)


@pytest.mark.asyncio
async def test_switch_between_builtin_models_applies_to_later_turns(monkeypatch, tmp_path):
    _install(monkeypatch)

    async with austere.Client(_config(tmp_path)) as client:
        before = client.status()
        models = client.models()
        first = await client.ask("hello")
        result = await client.set_model("openrouter", "openai/gpt-5.4-mini")
        second = await client.ask("again")
        after = client.status()
        history = client.history()

    assert (before.provider, before.model) == ("deepseek", "deepseek-v4-pro")
    assert {(m.provider, m.model, m.current) for m in models} == {
        ("deepseek", "deepseek-v4-pro", True),
        ("openrouter", "openai/gpt-5.4-mini", False),
    }
    assert first.answer == "answer from deepseek-v4-pro"
    assert (result.status, result.provider, result.model_name) == ("changed", "openrouter", "openai/gpt-5.4-mini")
    assert second.answer == "answer from openai/gpt-5.4-mini"
    assert (after.provider, after.model, after.reasoning) == ("openrouter", "openai/gpt-5.4-mini", result.reasoning)
    assert [m.role for m in history.messages] == ["user", "assistant", "user", "assistant"]


@pytest.mark.asyncio
async def test_llm_options_follow_the_starting_model_and_effort_still_wins(monkeypatch, tmp_path):
    factory = _install(monkeypatch)
    options = {"temperature": 0.9, "reasoning_effort": "high"}

    async with austere.Client(_config(tmp_path, llm_options=options)) as client:
        unchanged = await client.set_model("deepseek", "deepseek-v4-pro")
        reasoning = client.reasoning_options("deepseek", "deepseek-v4-pro")
        maxed = await client.set_model("deepseek", "deepseek-v4-pro", "max")
        maxed_config = factory.created[-1].config
        status = client.status()
        await client.set_model("openrouter", "openai/gpt-5.4-mini")
        other_config = factory.created[-1].config
        back = await client.set_model("deepseek", "deepseek-v4-pro")
        back_config = factory.created[-1].config

    assert unchanged.status == "unchanged"
    assert "max" in reasoning.options and reasoning.selected == "default"
    assert maxed.status == "changed" and status.reasoning == "max"
    assert (maxed_config["reasoning_effort"], maxed_config["temperature"]) == ("max", 0.9)
    assert other_config["temperature"] != 0.9
    assert back.status == "changed"
    assert (back_config["reasoning_effort"], back_config["temperature"]) == ("high", 0.9)


@pytest.mark.asyncio
async def test_rejected_switch_keeps_model_and_history(monkeypatch, tmp_path):
    factory = _install(monkeypatch)

    async with austere.Client(_catalog_config(tmp_path)) as client:
        await client.ask("hello")
        before = client.history()
        rejected = await client.set_model("ds", "small")
        with pytest.raises(austere.AustereConfigurationError):
            await client.set_model("ds", "missing")
        with pytest.raises(austere.AustereConfigurationError):
            # Native single tokens pass through (no effort whitelist); this is not one.
            await client.set_model("ds", "pro", "very high")
        status = client.status()
        after = client.history()
        answer = await client.ask("again")

    assert (rejected.status, rejected.code, rejected.model) == ("rejected", "context_budget", "pro")
    assert (status.provider, status.model) == ("ds", "pro")
    assert after == before
    assert answer.answer == "answer from deepseek-v4-pro"
    assert [llm.config["model_name"] for llm in factory.created].count("deepseek-v4-flash") == 1


@pytest.mark.asyncio
async def test_switching_requires_an_idle_client(monkeypatch, tmp_path):
    gate = asyncio.Event()
    factory = _install(monkeypatch, gate)

    async with austere.Client(_config(tmp_path)) as client:
        turn = asyncio.create_task(client.ask("hello"))
        await factory.created[0].entered.wait()
        with pytest.raises(austere.AustereStateError):
            await client.set_model("openrouter", "openai/gpt-5.4-mini")
        assert client.models()  # queries stay available mid-turn
        gate.set()
        await turn
        assert client.status().model == "deepseek-v4-pro"


@pytest.mark.asyncio
async def test_start_survives_an_unrepresentable_catalog(monkeypatch, tmp_path):
    _install(monkeypatch)

    def unavailable(**kwargs):
        raise ValueError("the initial model selection is unavailable")

    monkeypatch.setattr("austere.app.factory.ModelSelection", unavailable)
    async with austere.Client(_config(tmp_path)) as client:
        answer = await client.ask("hello")
        status = client.status()
        with pytest.raises(austere.AustereConfigurationError, match="unavailable"):
            client.models()
        with pytest.raises(austere.AustereConfigurationError, match="unavailable"):
            await client.set_model("openrouter", "openai/gpt-5.4-mini")

    assert answer.answer == "answer from deepseek-v4-pro"
    assert (status.provider, status.model) == ("deepseek", "deepseek-v4-pro")


@pytest.mark.asyncio
async def test_inheriting_subagents_follow_the_switch(monkeypatch, tmp_path):
    _install(monkeypatch)
    seen = {}

    def spawn_executor(**kwargs):
        seen["parent_selection"] = kwargs.get("parent_selection")

        async def execute(request, *, on_event=None):  # pragma: no cover - never spawned here
            raise AssertionError

        return execute

    monkeypatch.setattr("austere.app.factory.build_subagent_spawn_executor", spawn_executor)
    async with austere.Client(_config(tmp_path)) as client:
        assert seen["parent_selection"]() == ("deepseek", "deepseek-v4-pro")
        await client.set_model("openrouter", "openai/gpt-5.4-mini")
        assert seen["parent_selection"]() == ("openrouter", "openai/gpt-5.4-mini")


@pytest.mark.asyncio
async def test_notification_during_a_switch_wakes_once_the_switch_ends(monkeypatch, tmp_path):
    factory = _install(monkeypatch)
    release = asyncio.Event()
    closing = asyncio.Event()

    async with austere.Client(_config(tmp_path)) as client:
        await client.ask("hello")
        old = factory.created[0]

        async def slow_close():
            closing.set()
            await release.wait()

        old.close = slow_close
        waiter = asyncio.create_task(client.wait_for_wake())
        switch = asyncio.create_task(client.set_model("openrouter", "openai/gpt-5.4-mini"))
        await closing.wait()
        client.notify("ci", "build 88 is green")
        await asyncio.sleep(0.05)
        assert not waiter.done()
        release.set()
        await switch
        await asyncio.wait_for(waiter, timeout=1)
        assert client.status().wake_pending is True


@pytest.mark.asyncio
async def test_open_client_can_switch_after_same_service_reconfiguration(monkeypatch, tmp_path):
    from austere.app.onboarding import save_setup, setup_snapshot
    from austere.app.provider_presets import SETUP_SERVICES

    _install(monkeypatch)
    service = SETUP_SERVICES[0]
    for model in ("model-b", "model-a"):
        save_setup(setup_snapshot(), service, service.url, model, "first-test-only")
    async with austere.Client(_config(tmp_path, read_settings=True)) as client:
        client.reasoning_options(service.name, "model-a")
        save_setup(setup_snapshot(), service, service.url, "model-c", "second-test-only")
        client.reasoning_options(service.name, "model-a")
        result = await client.set_model(service.name, "model-b")
        assert result.status == "changed"
        assert (await client.ask("hello")).answer == "answer from model-b"
        assert {model.model for model in client.models()} == {"model-a", "model-b"}

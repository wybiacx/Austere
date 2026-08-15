from __future__ import annotations

import pytest

from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.core.llm import LLMFactory
from tests.helpers.sdk_api import _FinalOnlyLLM, _write_settings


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

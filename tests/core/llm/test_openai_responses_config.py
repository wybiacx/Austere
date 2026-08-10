from __future__ import annotations

import json
import os

from austere.app.config import resolve_config, resolve_model_name, resolve_token_budget
from austere.app.settings_file import load_settings
from austere.core.llm.capabilities import ModelCapabilities
from austere.core.llm.messages import (
    LLMMessage,
    LLMToolSchema,
    TextBlock,
)
from austere.core.llm.openai_responses import (
    OpenAIResponsesLLM,
    build_openai_responses_request,
    serialize_tool_schema_to_openai_responses,
)
from austere.core.tools.implementations.filesystem.provider import build_filesystem_provider
from austere.core.tools.implementations.shell.provider import build_execution_provider


def test_phase4_openai_responses_config_alias_is_registered(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    path = tmp_path / "setting.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "openai-main": {
                        "type": "openai_responses",
                        "api_key_env": "OPENAI_API_KEY",
                        "models": {"mini": {"model_name": "gpt-5.4-mini"}},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(path)

    config = resolve_config("openai-main", "mini", settings=settings)

    assert resolve_model_name("openai-main", "mini", settings=settings) == "gpt-5.4-mini"
    assert resolve_token_budget("openai-main", None, settings, "mini") == 200_000
    assert config["provider"] == "openai_responses"
    assert config["api_key"] == "test-key"
    assert config["base_url"] == "https://api.openai.com/v1"


def test_phase4_openai_responses_auto_prompt_cache_key_is_stable_for_run_model_tools_and_instructions():
    tool = LLMToolSchema(name="echo", description="Echo text.", input_schema={"type": "object"})
    messages = [
        LLMMessage(role="system", content=[TextBlock("System.")]),
        LLMMessage(role="user", content=[TextBlock("hello")]),
    ]

    first = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-1",
    )
    second = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-1",
    )
    different_run = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-2",
    )
    different_tools = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=messages,
        tools=[LLMToolSchema(name="other", description="Other.", input_schema={"type": "object"})],
        prompt_cache_run_id="run-1",
    )
    different_model = build_openai_responses_request(
        model_name="gpt-other",
        default_kwargs={},
        messages=messages,
        tools=[tool],
        prompt_cache_run_id="run-1",
    )
    different_instructions = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={},
        messages=[
            LLMMessage(role="system", content=[TextBlock("Different system.")]),
            LLMMessage(role="user", content=[TextBlock("hello")]),
        ],
        tools=[tool],
        prompt_cache_run_id="run-1",
    )

    assert first.payload["prompt_cache_key"].startswith("ar-v1-")
    assert len(first.payload["prompt_cache_key"]) <= 64
    assert first.payload["prompt_cache_key"] == second.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_run.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_tools.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_model.payload["prompt_cache_key"]
    assert first.payload["prompt_cache_key"] != different_instructions.payload["prompt_cache_key"]


def test_phase4_openai_responses_auto_prompt_cache_key_respects_explicit_value():
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={"prompt_cache_key": "manual-key"},
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        prompt_cache_run_id="run-1",
    )

    assert request.payload["prompt_cache_key"] == "manual-key"


def test_phase4_openai_responses_tool_schema_defaults_to_non_strict_for_existing_tools():
    tool = LLMToolSchema(
        name="echo",
        description="Echo text.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
    )
    strict_tool = LLMToolSchema(
        name="strict_echo",
        description="Echo text.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        raw={"strict": True},
    )

    assert serialize_tool_schema_to_openai_responses(tool)["strict"] is False
    assert serialize_tool_schema_to_openai_responses(strict_tool)["strict"] is True


def test_phase4_openai_responses_first_party_tool_schemas_are_not_strict_by_default(tmp_path):
    filesystem = build_filesystem_provider(mode="host", workspace=[str(tmp_path)])
    execution = build_execution_provider(
        mode="host",
        workspace=[str(tmp_path)],
        minimal_env=False,
        env_allow=[],
    )
    tools = [
        LLMToolSchema(
            name=definition.name,
            description=definition.description,
            input_schema=definition.schema,
        )
        for definition in filesystem.list() + execution.list()
    ]
    exec_tool = "shell" if os.name == "nt" else "bash"
    response_tools = [
        serialize_tool_schema_to_openai_responses(tool) for tool in tools if tool.name in {"read_file", exec_tool}
    ]

    assert {tool["name"] for tool in response_tools} == {"read_file", exec_tool}
    assert all(tool["strict"] is False for tool in response_tools)


def test_phase4_openai_responses_request_respects_reasoning_parallel_and_max_output_capabilities():
    request = build_openai_responses_request(
        model_name="gpt-test",
        default_kwargs={
            "reasoning_effort": "high",
            "reasoning": {"effort": "medium"},
            "parallel_tool_calls": True,
            "max_output_tokens": 8192,
        },
        messages=[LLMMessage(role="user", content=[TextBlock("hello")])],
        capabilities=ModelCapabilities(reasoning=False, parallel_tool_calls=False, max_output_tokens=1024),
    )

    assert "reasoning" not in request.payload
    assert "parallel_tool_calls" not in request.payload
    assert request.payload["max_output_tokens"] == 1024
    assert request.ignored_kwargs == {
        "reasoning_effort": "high",
        "reasoning": {"effort": "medium"},
        "parallel_tool_calls": True,
    }


def test_phase4_openai_responses_default_capabilities():
    llm = OpenAIResponsesLLM(model_name="gpt-test", api_key="not-needed")

    assert llm.capabilities == ModelCapabilities(
        tool_calling=True,
        json_mode=True,
        structured_output=True,
        reasoning=True,
        vision=True,
        stream_usage=True,
        parallel_tool_calls=True,
        context_window=200_000,
    )

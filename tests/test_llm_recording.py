from __future__ import annotations

import json
from pathlib import Path

import pytest

from austere.app.cli import build_parser
from austere.app.config import resolve_config
from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.llm import ModelCapabilities
from austere.core.llm.chat_completions_compatible import (
    ChatCompletionsCompatibleLLM,
    StreamParseState,
    finish_chat_completion_stream,
    parse_chat_completion_response,
    parse_chat_completion_stream_chunk,
)
from austere.core.llm.errors import LLMCapabilityError, LLMStreamInterrupted
from austere.core.llm.messages import (
    ImageBlock,
    LLMMessage,
    LLMToolResult,
    ReasoningContent,
    TextBlock,
    serialize_llm_message_to_openai_chat,
)
from austere.core.llm.openrouter import OpenRouterLLM
from austere.core.llm.recording import (
    ChatCompletionsRecordingLLM,
    LLMRecordingConfig,
    _request_metadata,
    stream_chunk_fixture_dict,
)
from tests.llm_helpers import llm_user

_LLM_FIXTURE_DIR = Path(__file__).parent / "fixtures" / "llm"


def test_raw_stream_parser_preserves_deepseek_reasoning_content_wire_metadata():
    state = StreamParseState(reasoning_details=[])
    chunks = parse_chat_completion_stream_chunk(
        {
            "choices": [
                {
                    "delta": {"reasoning_content": "thinking"},
                    "finish_reason": None,
                }
            ]
        },
        state,
    )

    assert len(chunks) == 1
    assert chunks[0].delta_type == "reasoning"
    assert chunks[0].text == "thinking"
    assert chunks[0].reasoning_metadata == {
        "wire_format": "chat_completions",
        "wire_reasoning_field": "reasoning_content",
    }


def test_raw_stream_parser_preserves_openai_reasoning_wire_metadata():
    state = StreamParseState(reasoning_details=[])
    chunks = parse_chat_completion_stream_chunk(
        {
            "choices": [
                {
                    "delta": {"reasoning": "thinking"},
                    "finish_reason": None,
                }
            ]
        },
        state,
    )

    assert len(chunks) == 1
    assert chunks[0].delta_type == "reasoning"
    assert chunks[0].text == "thinking"
    assert chunks[0].reasoning_metadata == {
        "wire_format": "chat_completions",
        "wire_reasoning_field": "reasoning",
    }


def test_raw_stream_parser_does_not_treat_unknown_thinking_as_reasoning():
    state = StreamParseState(reasoning_details=[])
    chunks = parse_chat_completion_stream_chunk(
        {
            "choices": [
                {
                    "delta": {"thinking": "provider-specific"},
                    "finish_reason": None,
                }
            ]
        },
        state,
    )

    assert chunks == []


def test_raw_stream_parser_handles_tool_calls_usage_and_reasoning_details():
    state = StreamParseState(reasoning_details=[])
    first = parse_chat_completion_stream_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "reasoning_details": [{"type": "summary", "text": "detail"}],
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                            }
                        ],
                    },
                    "finish_reason": None,
                }
            ]
        },
        state,
    )
    second = parse_chat_completion_stream_chunk(
        {
            "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        },
        state,
    )
    done = finish_chat_completion_stream(state)

    assert second == []
    assert first[0].delta_type == "tool_call"
    assert first[0].tool_id == "call_1"
    assert first[0].tool_name == "echo"
    assert first[0].tool_args == '{"text":"hi"}'
    assert done.finish_reason == "tool_calls"
    assert done.reasoning_details == [{"type": "summary", "text": "detail"}]
    assert done.reasoning_metadata == {"wire_format": "chat_completions"}
    assert done.usage == {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}


def test_raw_stream_parser_merges_openrouter_anthropic_reasoning_text_signature_chunks():
    state = StreamParseState(reasoning_details=[])
    raw_chunks = [
        {
            "choices": [
                {
                    "delta": {
                        "reasoning_details": [
                            {
                                "type": "reasoning.text",
                                "format": "anthropic-claude-v1",
                                "index": 0,
                                "text": "I",
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "reasoning_details": [
                            {
                                "type": "reasoning.text",
                                "format": "anthropic-claude-v1",
                                "index": 0,
                                "text": "'m checking the repository.",
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "reasoning_details": [
                            {
                                "type": "reasoning.text",
                                "format": "anthropic-claude-v1",
                                "index": 0,
                                "signature": "sig_1",
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
    ]

    for raw in raw_chunks:
        parse_chat_completion_stream_chunk(raw, state)
    done = finish_chat_completion_stream(state)

    assert done.reasoning_details == [
        {
            "type": "reasoning.text",
            "format": "anthropic-claude-v1",
            "index": 0,
            "text": "I'm checking the repository.",
            "signature": "sig_1",
        }
    ]


def test_raw_non_stream_parser_preserves_message_and_usage():
    result = parse_chat_completion_response(
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": '{"ok":true}',
                    }
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        }
    )

    assert result.message_raw == {"role": "assistant", "content": '{"ok":true}'}
    assert result.usage == {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}


def test_raw_non_stream_parser_keeps_reasoning_wire_fields_out_of_message_metadata():
    result = parse_chat_completion_response(
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "answer",
                        "reasoning_content": "hidden",
                        "reasoning_details": [{"type": "summary", "text": "tool needed"}],
                        "custom_provider_field": "kept",
                    }
                }
            ],
        }
    )

    assert result.message is not None
    assert result.message.reasoning == ReasoningContent(
        text="hidden",
        details=[{"type": "summary", "text": "tool needed"}],
        metadata={
            "wire_format": "chat_completions",
            "wire_reasoning_field": "reasoning_content",
        },
    )
    assert result.message.metadata == {"custom_provider_field": "kept"}
    assert serialize_llm_message_to_openai_chat(result.message) == {
        "role": "assistant",
        "content": "answer",
        "reasoning_content": "hidden",
        "reasoning_details": [{"type": "summary", "text": "tool needed"}],
    }


@pytest.mark.asyncio
async def test_chat_completions_stream_wraps_transport_disconnect():
    llm = ChatCompletionsCompatibleLLM(
        model_name="model",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
    )
    llm.client = _FakeClient(
        [
            {
                "choices": [
                    {
                        "delta": {"content": "partial"},
                        "finish_reason": None,
                    }
                ]
            },
            RemoteProtocolError("peer closed connection without sending complete message body"),
        ]
    )

    chunks = []
    with pytest.raises(LLMStreamInterrupted, match="peer closed connection"):
        async for chunk in llm.generate_stream([llm_user("hello")]):
            chunks.append(chunk)

    assert len(chunks) == 1
    assert chunks[0].delta_type == "text"
    assert chunks[0].text == "partial"


@pytest.mark.asyncio
async def test_chat_completions_stream_preserves_transport_error_before_stream_created():
    llm = ChatCompletionsCompatibleLLM(
        model_name="model",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
    )
    llm.client = _FakeClient(RemoteProtocolError("connect failed"))

    with pytest.raises(RemoteProtocolError, match="connect failed"):
        [_ async for _ in llm.generate_stream([llm_user("hello")])]


@pytest.mark.asyncio
async def test_chat_completions_stream_preserves_transport_error_before_model_delta():
    llm = ChatCompletionsCompatibleLLM(
        model_name="model",
        api_key="not-needed",
        base_url="http://127.0.0.1/v1",
    )
    llm.client = _FakeClient(
        [
            {"choices": []},
            RemoteProtocolError("stream failed before model output"),
        ]
    )

    with pytest.raises(RemoteProtocolError, match="stream failed before model output"):
        [_ async for _ in llm.generate_stream([llm_user("hello")])]


@pytest.mark.asyncio
async def test_record_stream_yields_parsed_chunks_and_writes_raw_fixture(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="record",
            fixture_name="stream",
            fixture_dir=fixture_dir,
        ),
        wrapped=_FakeWrappedLLM(
            [
                {
                    "choices": [
                        {
                            "delta": {"reasoning_content": "think"},
                            "finish_reason": None,
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {"content": "answer"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"total_tokens": 4},
                },
            ]
        ),
        default_kwargs={"temperature": 0.3},
    )

    chunks = [chunk async for chunk in llm.generate_stream([llm_user("secret prompt")])]

    assert [chunk.delta_type for chunk in chunks] == ["reasoning", "text", "done"]
    assert chunks[0].reasoning_metadata == {
        "wire_format": "chat_completions",
        "wire_reasoning_field": "reasoning_content",
    }
    fixture = json.loads((fixture_dir / "stream.json").read_text(encoding="utf-8"))
    assert fixture["entries"][0]["raw_stream_chunks"][0]["choices"][0]["delta"] == {"reasoning_content": "think"}
    assert "secret prompt" not in json.dumps(fixture["entries"][0]["request_summary"], ensure_ascii=False)


@pytest.mark.asyncio
async def test_record_stream_preserves_transport_error_before_stream_created(tmp_path):
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="record",
            fixture_name="stream",
            fixture_dir=tmp_path / "fixtures",
        ),
        wrapped=_FakeWrappedLLM(RemoteProtocolError("connect failed")),
    )

    with pytest.raises(RemoteProtocolError, match="connect failed"):
        [_ async for _ in llm.generate_stream([llm_user("hello")])]


def test_record_overwrite_clears_existing_fixture_immediately(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(
        fixture_dir / "stream.json",
        [
            {
                "provider": "deepseek",
                "model": "old",
                "method": "generate_stream",
                "request_hash": "old",
                "request_summary": {},
                "raw_stream_chunks": [],
            }
        ],
    )

    ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="record",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            overwrite=True,
        ),
        wrapped=_FakeWrappedLLM([]),
    )

    data = json.loads((fixture_dir / "stream.json").read_text(encoding="utf-8"))
    assert data == {"schema_version": 1, "fixture": "stream", "entries": []}


def test_recording_llm_inherits_wrapped_capabilities_in_record_mode(tmp_path):
    capabilities = ModelCapabilities(tool_calling=True, json_mode=True, context_window=64000)
    wrapped = _FakeWrappedLLM([], capabilities=capabilities)

    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="record",
            fixture_name="stream",
            fixture_dir=tmp_path / "fixtures",
        ),
        wrapped=wrapped,
    )

    assert llm.capabilities == capabilities


@pytest.mark.asyncio
async def test_recording_llm_record_mode_applies_openrouter_session_kwargs(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    wrapped = OpenRouterLLM(
        model_name="openrouter-model",
        api_key="not-needed",
        openrouter_session=True,
        current_run_id=lambda: "run-record",
        extra_body={"reasoning": {"effort": "medium"}},
    )
    wrapped.client = _FakeClient(
        [
            {
                "choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 4},
            }
        ]
    )
    llm = ChatCompletionsRecordingLLM(
        provider="openrouter",
        model_name="openrouter-model",
        config=LLMRecordingConfig(
            mode="record",
            fixture_name="stream",
            fixture_dir=fixture_dir,
        ),
        wrapped=wrapped,
    )

    [_ async for _ in llm.generate_stream([llm_user("hello")])]

    call = wrapped.client.chat.completions.calls[0]
    assert call["extra_body"] == {
        "reasoning": {"effort": "medium"},
        "session_id": "run-record",
    }
    fixture = json.loads((fixture_dir / "stream.json").read_text(encoding="utf-8"))
    assert "extra_body" in fixture["entries"][0]["request_summary"]["kwargs_keys"]


@pytest.mark.asyncio
async def test_openrouter_recorded_session_id_does_not_affect_replay_hash(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    wrapped = OpenRouterLLM(
        model_name="openrouter-model",
        api_key="not-needed",
        openrouter_session=True,
        current_run_id=lambda: "record-run",
        extra_body={"reasoning": {"effort": "medium"}},
    )
    wrapped.client = _FakeClient(
        [
            {
                "choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 4},
            }
        ]
    )
    recorder = ChatCompletionsRecordingLLM(
        provider="openrouter",
        model_name="openrouter-model",
        config=LLMRecordingConfig(mode="record", fixture_name="stream", fixture_dir=fixture_dir),
        wrapped=wrapped,
    )
    [_ async for _ in recorder.generate_stream([llm_user("hello")])]

    replay = ChatCompletionsRecordingLLM(
        provider="openrouter",
        model_name="openrouter-model",
        config=LLMRecordingConfig(mode="replay", fixture_name="stream", fixture_dir=fixture_dir),
        default_kwargs={"extra_body": {"reasoning": {"effort": "medium"}}},
    )

    chunks = [chunk async for chunk in replay.generate_stream([llm_user("hello")])]

    assert [chunk.delta_type for chunk in chunks] == ["text", "done"]


def test_request_hash_ignores_openrouter_session_id():
    messages = [{"role": "user", "content": "hello"}]
    first = _request_metadata(
        provider="openrouter",
        model="model",
        method="generate_stream",
        messages=messages,
        tools=None,
        kwargs={"extra_body": {"reasoning": {"effort": "medium"}, "session_id": "run-a"}},
    )
    second = _request_metadata(
        provider="openrouter",
        model="model",
        method="generate_stream",
        messages=messages,
        tools=None,
        kwargs={"extra_body": {"reasoning": {"effort": "medium"}, "session_id": "run-b"}},
    )

    assert first["request_hash"] == second["request_hash"]


def test_request_hash_keeps_non_openrouter_session_id():
    messages = [{"role": "user", "content": "hello"}]
    first = _request_metadata(
        provider="deepseek",
        model="model",
        method="generate_stream",
        messages=messages,
        tools=None,
        kwargs={"extra_body": {"session_id": "run-a"}},
    )
    second = _request_metadata(
        provider="deepseek",
        model="model",
        method="generate_stream",
        messages=messages,
        tools=None,
        kwargs={"extra_body": {"session_id": "run-b"}},
    )

    assert first["request_hash"] != second["request_hash"]


def test_recording_llm_accepts_explicit_capabilities_in_replay_mode(tmp_path):
    capabilities = ModelCapabilities(json_mode=True, context_window=32000)
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(fixture_dir / "stream.json", [])

    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            strict=False,
        ),
        capabilities=capabilities,
    )

    assert llm.capabilities == capabilities


@pytest.mark.asyncio
async def test_recording_llm_record_mode_applies_chat_capability_filters(tmp_path):
    capabilities = ModelCapabilities(reasoning=False, parallel_tool_calls=False, max_output_tokens=1024)
    wrapped = _FakeWrappedLLM(
        [
            {
                "choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 4},
            }
        ],
        capabilities=capabilities,
    )
    wrapped.kwargs = {
        "reasoning_effort": "high",
        "extra_body": {"reasoning": {"effort": "medium"}, "foo": 1},
        "parallel_tool_calls": True,
        "max_tokens": 4096,
    }
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="record",
            fixture_name="stream",
            fixture_dir=tmp_path / "fixtures",
        ),
        wrapped=wrapped,
    )
    messages = [
        LLMMessage(
            role="assistant",
            content=[TextBlock("answer")],
            reasoning=ReasoningContent(
                text="hidden",
                details=[{"type": "summary", "text": "hidden details"}],
                metadata={
                    "wire_format": "chat_completions",
                    "wire_reasoning_field": "reasoning_content",
                },
            ),
        )
    ]

    [_ async for _ in llm.generate_stream(messages)]

    call = wrapped.client.chat.completions.calls[0]
    assert call["messages"] == [{"role": "assistant", "content": "answer"}]
    assert "reasoning_effort" not in call
    assert call["extra_body"] == {"foo": 1}
    assert "parallel_tool_calls" not in call
    assert call["max_tokens"] == 1024
    fixture = json.loads((tmp_path / "fixtures" / "stream.json").read_text(encoding="utf-8"))
    summary = fixture["entries"][0]["request_summary"]
    assert "reasoning_effort" not in summary["kwargs_keys"]
    assert "parallel_tool_calls" not in summary["kwargs_keys"]


@pytest.mark.asyncio
async def test_recording_llm_replay_rejects_historical_tool_loop_when_capability_disabled(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(fixture_dir / "stream.json", [])
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            strict=False,
        ),
        capabilities=ModelCapabilities(tool_calling=False),
    )
    messages = [
        LLMMessage(
            role="tool",
            content=[TextBlock("hi")],
            tool_result=LLMToolResult(tool_call_id="call_1", content=[TextBlock("hi")]),
        )
    ]

    with pytest.raises(LLMCapabilityError, match="tool calling"):
        [_ async for _ in llm.generate_stream(messages)]


@pytest.mark.asyncio
async def test_recording_llm_replay_rejects_images_when_vision_capability_disabled(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(fixture_dir / "stream.json", [])
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            strict=False,
        ),
        capabilities=ModelCapabilities(vision=False),
    )

    with pytest.raises(LLMCapabilityError, match="image input"):
        [
            _
            async for _ in llm.generate_stream(
                [LLMMessage(role="user", content=[ImageBlock(source="url", uri="https://example.test/image.png")])]
            )
        ]


@pytest.mark.asyncio
async def test_recording_llm_replay_does_not_hash_image_payloads(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(fixture_dir / "stream.json", [])
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            strict=False,
        ),
        capabilities=ModelCapabilities(vision=True),
    )

    with pytest.raises(RuntimeError, match="does not support image attachments"):
        [
            _
            async for _ in llm.generate_stream(
                [LLMMessage(role="user", content=[ImageBlock(source="base64", data="payload", mime_type="image/png")])]
            )
        ]


@pytest.mark.asyncio
async def test_replay_stream_uses_raw_parser_without_real_client(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(
        fixture_dir / "stream.json",
        [
            {
                "provider": "deepseek",
                "model": "model",
                "method": "generate_stream",
                "request_hash": "ignored",
                "request_summary": {},
                "raw_stream_chunks": [
                    {
                        "choices": [
                            {
                                "delta": {"reasoning_content": "think"},
                                "finish_reason": None,
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {"content": "answer"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"total_tokens": 4},
                    },
                ],
            }
        ],
    )
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            strict=False,
        ),
        default_kwargs={"temperature": 0.3},
    )

    chunks = [chunk async for chunk in llm.generate_stream([llm_user("hello")])]

    assert [stream_chunk_fixture_dict(chunk) for chunk in chunks] == [
        {
            "delta_type": "reasoning",
            "text": "think",
            "tool_index": 0,
            "tool_id": "",
            "tool_name": "",
            "tool_args": "",
            "reasoning_metadata": {
                "wire_format": "chat_completions",
                "wire_reasoning_field": "reasoning_content",
            },
            "reasoning_details": None,
            "usage": None,
            "finish_reason": "",
        },
        {
            "delta_type": "text",
            "text": "answer",
            "tool_index": 0,
            "tool_id": "",
            "tool_name": "",
            "tool_args": "",
            "reasoning_metadata": {},
            "reasoning_details": None,
            "usage": None,
            "finish_reason": "",
        },
        {
            "delta_type": "done",
            "text": "",
            "tool_index": 0,
            "tool_id": "",
            "tool_name": "",
            "tool_args": "",
            "reasoning_metadata": {},
            "reasoning_details": None,
            "usage": {"total_tokens": 4},
            "finish_reason": "stop",
        },
    ]


@pytest.mark.asyncio
async def test_committed_raw_fixture_replays_through_parser():
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="fixture-model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="raw_reasoning_content",
            fixture_dir=_LLM_FIXTURE_DIR,
            strict=False,
        ),
        default_kwargs={},
    )

    chunks = [chunk async for chunk in llm.generate_stream([llm_user("hello")])]

    assert chunks[0].delta_type == "reasoning"
    assert chunks[0].reasoning_metadata == {
        "wire_format": "chat_completions",
        "wire_reasoning_field": "reasoning_content",
    }
    assert chunks[1].text == "raw answer"


def test_committed_raw_fixtures_match_recorded_parsed_chunks():
    checked = 0
    for path in sorted(_LLM_FIXTURE_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for index, entry in enumerate(data.get("entries") or []):
            expected = entry.get("expected_parsed_chunks")
            if not expected:
                continue
            assert _parse_recorded_stream_entry(entry) == expected, f"{path.name} entry {index}"
            checked += 1

    assert checked


def test_committed_raw_fixtures_do_not_store_full_requests():
    allowed_entry_keys = {
        "expected_parsed_chunks",
        "method",
        "model",
        "provider",
        "raw_response",
        "raw_stream_chunks",
        "request_hash",
        "request_summary",
    }
    allowed_summary_keys = {
        "json_mode",
        "kwargs_keys",
        "message_count",
        "message_roles",
        "tool_names",
    }

    for path in sorted(_LLM_FIXTURE_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for entry in data.get("entries") or []:
            assert set(entry) <= allowed_entry_keys
            assert set(entry.get("request_summary") or {}) <= allowed_summary_keys
            assert "messages" not in entry
            assert "tools" not in entry
            assert "kwargs" not in entry


@pytest.mark.asyncio
async def test_recorded_basic_fixture_replays_all_entries_through_wrapper():
    data = json.loads((_LLM_FIXTURE_DIR / "basic_test.json").read_text(encoding="utf-8"))
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="deepseek-v4-pro",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="basic_test",
            fixture_dir=_LLM_FIXTURE_DIR,
            strict=False,
        ),
        default_kwargs={},
    )

    for entry in data["entries"]:
        chunks = [stream_chunk_fixture_dict(chunk) async for chunk in llm.generate_stream([llm_user("dummy")])]
        assert chunks == entry["expected_parsed_chunks"]


def test_recorded_basic_fixture_covers_tool_call_path():
    data = json.loads((_LLM_FIXTURE_DIR / "basic_test.json").read_text(encoding="utf-8"))
    tool_call_chunks = [
        chunk
        for entry in data["entries"]
        for chunk in entry.get("expected_parsed_chunks") or []
        if chunk.get("delta_type") == "tool_call"
    ]

    assert tool_call_chunks
    assert "".join(chunk.get("tool_name") or "" for chunk in tool_call_chunks) == "list_directory"
    assert "/Users/wybiacx/Project/Austere" in "".join(chunk.get("tool_args") or "" for chunk in tool_call_chunks)


@pytest.mark.asyncio
async def test_strict_replay_mismatch_does_not_leak_prompt(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(
        fixture_dir / "stream.json",
        [
            {
                "provider": "deepseek",
                "model": "model",
                "method": "generate_stream",
                "request_hash": "not-the-real-hash",
                "request_summary": {},
                "raw_stream_chunks": [],
            }
        ],
    )
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(mode="replay", fixture_name="stream", fixture_dir=fixture_dir),
        default_kwargs={"temperature": 0.3},
    )

    with pytest.raises(RuntimeError) as exc_info:
        [_ async for _ in llm.generate_stream([llm_user("secret prompt")])]

    message = str(exc_info.value)
    assert "request_hash" in message
    assert "secret prompt" not in message


@pytest.mark.asyncio
async def test_strict_replay_reports_unused_entries(tmp_path):
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(
        fixture_dir / "stream.json",
        [
            {
                "provider": "deepseek",
                "model": "model",
                "method": "generate_stream",
                "request_hash": "ignored",
                "request_summary": {},
                "raw_stream_chunks": [],
            }
        ],
    )
    llm = ChatCompletionsRecordingLLM(
        provider="deepseek",
        model_name="model",
        config=LLMRecordingConfig(
            mode="replay",
            fixture_name="stream",
            fixture_dir=fixture_dir,
            strict=True,
        ),
        default_kwargs={"temperature": 0.3},
    )

    with pytest.raises(RuntimeError, match="unused"):
        llm.assert_replay_complete()


def test_cli_llm_record_and_replay_are_mutually_exclusive():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--llm-record", "one", "--llm-replay", "two"])


def test_replay_config_can_skip_missing_api_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    config = resolve_config("deepseek", None, require_api_key=False)

    assert config["api_key"] == "replay-not-needed"


@pytest.mark.asyncio
async def test_runtime_replay_starts_without_provider_api_key(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    fixture_dir = tmp_path / "fixtures"
    _write_fixture(fixture_dir / "empty.json", [])

    runtime = AgentRuntimeV2(
        llm_config=resolve_config("deepseek", None, require_api_key=False),
        instructions=InstructionBundle(),
        llm_recording=LLMRecordingConfig(
            mode="replay",
            fixture_name="empty",
            fixture_dir=fixture_dir,
            strict=False,
        ),
    )

    await runtime.start(approval_callback=None)
    try:
        assert isinstance(runtime._llm, ChatCompletionsRecordingLLM)
        assert runtime._llm.wrapped is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_openai_responses_record_replay_is_explicitly_unsupported(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "openai_responses",
            "model_name": "gpt-test",
            "api_key": "replay-not-needed",
            "base_url": "https://api.openai.com/v1",
        },
        instructions=InstructionBundle(),
        llm_recording=LLMRecordingConfig(
            mode="replay",
            fixture_name="empty",
            fixture_dir=tmp_path,
            strict=False,
        ),
    )

    with pytest.raises(RuntimeError, match="not supported for openai_responses"):
        await runtime.start(approval_callback=None)


@pytest.mark.asyncio
async def test_runtime_close_closes_provider_when_replay_has_unused_entries(tmp_path):
    runtime = _RuntimeWithCloseSpy()
    runtime._llm = _UnusedReplayLLM()
    runtime.provider = _AsyncCloseProvider()

    with pytest.raises(RuntimeError, match="unused"):
        await runtime.close()

    assert runtime.provider.closed is True


class _FakeWrappedLLM:
    model_name = "model"
    kwargs = {"temperature": 0.3}
    client = None
    capabilities = ModelCapabilities()

    def __init__(self, raw_chunks: list[dict] | Exception, *, capabilities: ModelCapabilities | None = None):
        if capabilities is not None:
            self.capabilities = capabilities
        self.client = _FakeClient(raw_chunks)


class _FakeClient:
    def __init__(self, raw_chunks: list[dict] | Exception):
        self.chat = _FakeChat(raw_chunks)


class _FakeChat:
    def __init__(self, raw_chunks: list[dict] | Exception):
        self.completions = _FakeCompletions(raw_chunks)


class _FakeCompletions:
    def __init__(self, raw_chunks: list[dict] | Exception):
        self.raw_chunks = raw_chunks
        self.calls: list[dict] = []

    async def create(self, **_kwargs):
        self.calls.append(dict(_kwargs))
        if isinstance(self.raw_chunks, Exception):
            raise self.raw_chunks

        async def _stream():
            for raw in self.raw_chunks:
                if isinstance(raw, Exception):
                    raise raw
                yield _RawObject(raw)

        return _stream()


class _RawObject:
    def __init__(self, raw: dict):
        self.raw = raw

    def model_dump(self) -> dict:
        return self.raw


class RemoteProtocolError(Exception):
    pass


RemoteProtocolError.__module__ = "httpx"


class _UnusedReplayLLM:
    def assert_replay_complete(self) -> None:
        raise RuntimeError("unused entries")


class _AsyncCloseProvider:
    def __init__(self):
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _RuntimeWithCloseSpy:
    close = AgentRuntimeV2.close


def _write_fixture(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "fixture": path.stem,
                "entries": entries,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _parse_recorded_stream_entry(entry: dict) -> list[dict]:
    state = StreamParseState(reasoning_details=[])
    chunks = []
    for raw in entry.get("raw_stream_chunks") or []:
        chunks.extend(stream_chunk_fixture_dict(chunk) for chunk in parse_chat_completion_stream_chunk(raw, state))
    chunks.append(stream_chunk_fixture_dict(finish_chat_completion_stream(state)))
    return chunks

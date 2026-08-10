from __future__ import annotations

import pytest

from austere.core.llm.openrouter import OpenRouterLLM
from tests.helpers.chat_completions_capture import _CaptureClient
from tests.helpers.llm_messages import llm_from_dict


@pytest.mark.asyncio
async def test_openrouter_injects_run_scoped_session_without_dropping_reasoning():
    llm = OpenRouterLLM(
        model_name="openrouter-test",
        api_key="not-needed",
        openrouter_session=True,
        current_run_id=lambda: "run-123",
        extra_body={"reasoning": {"effort": "medium"}},
    )
    capture = _CaptureClient(
        stream_chunks=[
            {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"total_tokens": 1}},
        ],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture

    await llm.generate([llm_from_dict({"role": "user", "content": "hello"})])

    assert capture.calls[0]["extra_body"] == {
        "reasoning": {"effort": "medium"},
        "session_id": "run-123",
    }


@pytest.mark.asyncio
async def test_openrouter_preserves_explicit_session_id():
    llm = OpenRouterLLM(
        model_name="openrouter-test",
        api_key="not-needed",
        openrouter_session=True,
        current_run_id=lambda: "run-123",
        extra_body={"reasoning": {"effort": "medium"}, "session_id": "manual"},
    )
    capture = _CaptureClient(
        stream_chunks=[],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture

    await llm.generate([llm_from_dict({"role": "user", "content": "hello"})])

    assert capture.calls[0]["extra_body"] == {
        "reasoning": {"effort": "medium"},
        "session_id": "manual",
    }


@pytest.mark.asyncio
async def test_openrouter_session_disabled_still_deep_merges_extra_body():
    llm = OpenRouterLLM(
        model_name="openrouter-test",
        api_key="not-needed",
        openrouter_session=False,
        current_run_id=lambda: "run-123",
        extra_body={"reasoning": {"effort": "medium"}, "default": True},
    )
    capture = _CaptureClient(
        stream_chunks=[],
        response={"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 1}},
    )
    llm.client = capture

    await llm.generate(
        [llm_from_dict({"role": "user", "content": "hello"})],
        extra_body={"reasoning": {"exclude": True}, "provider": {"order": ["Anthropic"]}},
    )

    assert capture.calls[0]["extra_body"] == {
        "reasoning": {"effort": "medium", "exclude": True},
        "default": True,
        "provider": {"order": ["Anthropic"]},
    }

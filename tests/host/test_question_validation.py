"""Drift guard: the host's pre-validation of question answers must agree with the SDK.

Each case runs through ``question_answer_problems`` and through a real SDK
turn whose ``on_question`` returns the same answer. The host rejects exactly
the answers the SDK would turn into ``interaction_error``.
"""

from __future__ import annotations

import pytest

import austere
from austere.core.llm import LLMFactory
from austere.host.interactions import question_answer_problems
from tests.helpers.sdk_api import ToolThenAnswer

QUESTIONS = [
    {"text": "Pick one", "choices": ["A", "B"]},
    {"text": "Pick any", "choices": ["X", "Y", "Z"], "multi": True},
]

CASES = {
    "single and multi": {"answers": {"q1": {"selected": ["1"]}, "q2": {"selected": ["1", "3"]}}},
    "custom answers": {"answers": {"q1": {"custom": "C"}, "q2": {"selected": ["2"], "custom": "also"}}},
    "canceled": {"canceled": True},
    "no answers": {"answers": {}},
    "missing question": {"answers": {"q1": {"selected": ["1"]}}},
    "extra question": {"answers": {"q1": {"selected": ["1"]}, "q2": {"selected": ["1"]}, "q3": {"custom": "x"}}},
    "unknown option": {"answers": {"q1": {"selected": ["9"]}, "q2": {"selected": ["1"]}}},
    "duplicate option": {"answers": {"q1": {"selected": ["1"]}, "q2": {"selected": ["1", "1"]}}},
    "two selections on single": {"answers": {"q1": {"selected": ["1", "2"]}, "q2": {"selected": ["1"]}}},
    "selection plus custom on single": {"answers": {"q1": {"selected": ["1"], "custom": "C"}, "q2": {"custom": "z"}}},
    "empty answer": {"answers": {"q1": {}, "q2": {"selected": ["1"]}}},
    "blank custom": {"answers": {"q1": {"custom": "  "}, "q2": {"selected": ["1"]}}},
}


def _response(reply: dict) -> austere.QuestionResponse:
    answers = {
        question_id: austere.QuestionAnswer(tuple(answer.get("selected", ())), answer.get("custom", ""))
        for question_id, answer in (reply.get("answers") or {}).items()
    }
    return austere.QuestionResponse(answers, canceled=reply.get("canceled", False))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(CASES))
async def test_host_and_sdk_agree_on_answer_validity(monkeypatch, tmp_path, name):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    llm = ToolThenAnswer("ask_user_question", {"questions": QUESTIONS})
    monkeypatch.setattr(LLMFactory, "create_llm", staticmethod(lambda **kwargs: llm))
    reply = CASES[name]
    seen: list[austere.QuestionRequest] = []

    async def on_question(request):
        seen.append(request)
        return _response(reply)

    config = austere.ClientConfig(
        provider="deepseek", workspace=tmp_path, run_store="memory", read_settings=False, home=tmp_path / "home"
    )
    try:
        await austere.ask("ask", config=config, on_question=on_question)
        sdk_accepts = True
    except austere.AustereExecutionError as exc:
        assert exc.code == "interaction_error"
        sdk_accepts = False

    (request,) = seen
    assert [q.id for q in request.questions] == ["q1", "q2"]
    host_accepts = question_answer_problems(request, reply) == []
    assert host_accepts == sdk_accepts

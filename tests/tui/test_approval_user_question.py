from __future__ import annotations

import pytest

from austere.tui import adapter as v2_adapter
from tests.helpers.tui_approval import _frontend, _invocation, _TtyStdin


@pytest.mark.asyncio
async def test_user_question_single_choice_returns_structured_answer(recording_console, monkeypatch):
    captured = {}

    async def fake_wizard(self, specs):
        captured["specs"] = specs
        return [(["low"], "")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk level?",
                        "mode": "single",
                        "options": [
                            {"id": "low", "label": "Low risk"},
                            {"id": "fast", "label": "Fast"},
                        ],
                    }
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["risk"]["mode"] == "single"
    assert result.answers["risk"]["selected"] == ["low"]
    assert result.answers["risk"]["custom"] == ""
    assert result.answers["risk"]["text"] == "Low risk"
    # The wizard runs live and erases itself: nothing about the menu, the
    # options, or the chosen answer is committed to scrollback.
    assert recording_console.export_text() == ""
    # The spec handed to the wizard keeps the multiple flag and raw options.
    assert captured["specs"][0]["multiple"] is False
    assert captured["specs"][0]["options"][0]["id"] == "low"


@pytest.mark.asyncio
async def test_user_question_compact_single_choice_returns_structured_answer(monkeypatch):
    async def fake_wizard(self, specs):
        # The compact form is normalized to positional ids "1"/"2".
        assert [option["id"] for option in specs[0]["options"]] == ["1", "2"]
        return [(["1"], "")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {"questions": [{"text": "Risk level?", "choices": ["Low risk", "Fast"]}]},
        )
    )

    assert result.answered is True
    assert result.answers["q1"]["selected"] == ["1"]
    assert result.answers["q1"]["text"] == "Low risk"


@pytest.mark.asyncio
async def test_user_question_multiple_choice_and_custom_returns_structured_answer(monkeypatch):
    async def fake_wizard(self, specs):
        assert specs[0]["multiple"] is True
        return [(["unit"], "also run smoke tests")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "verify",
                        "question": "Verification?",
                        "mode": "multiple",
                        "options": [
                            {"id": "unit", "label": "Unit tests"},
                            {"id": "integration", "label": "Integration tests"},
                        ],
                    }
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["verify"]["mode"] == "multiple"
    assert result.answers["verify"]["selected"] == ["unit"]
    assert result.answers["verify"]["custom"] == "also run smoke tests"
    assert result.answers["verify"]["text"] == "Unit tests; custom: also run smoke tests"


@pytest.mark.asyncio
async def test_user_question_answers_are_keyed_by_question_id(monkeypatch):
    async def fake_wizard(self, specs):
        return [(["a"], ""), (["b"], "")]

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "first",
                        "question": "First?",
                        "mode": "single",
                        "options": [{"id": "a", "label": "A"}, {"id": "a2", "label": "A2"}],
                    },
                    {
                        "id": "second",
                        "question": "Second?",
                        "mode": "single",
                        "options": [{"id": "b", "label": "B"}, {"id": "b2", "label": "B2"}],
                    },
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["first"]["selected"] == ["a"]
    assert result.answers["second"]["selected"] == ["b"]


@pytest.mark.asyncio
async def test_user_question_non_tty_uses_line_fallback(monkeypatch):
    class _NoTty:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("sys.stdin", _NoTty())
    replies = iter(["2", "1"])

    async def fake_read(self, label="", **kwargs):
        return next(replies)

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", fake_read)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                    },
                    {
                        "id": "verify",
                        "question": "Verify?",
                        "mode": "multiple",
                        "options": [{"id": "unit", "label": "Unit"}, {"id": "integ", "label": "Integ"}],
                    },
                ]
            },
        )
    )

    assert result.answered is True
    assert result.answers["risk"]["selected"] == ["fast"]
    assert result.answers["verify"]["selected"] == ["unit"]


@pytest.mark.asyncio
async def test_user_question_non_tty_single_select_custom_excludes_option(monkeypatch):
    class _NoTty:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("sys.stdin", _NoTty())
    # "1 3" = preset option 1 AND the custom row (index 3); then the custom text.
    replies = iter(["1 3", "my own view"])

    async def fake_read(self, label="", **kwargs):
        return next(replies)

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "read_prompt", fake_read)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                    }
                ]
            },
        )
    )

    assert result.answered is True
    # Single-select stays mutually exclusive: the custom answer wins, the preset
    # option is dropped — the model never gets two answers for one question.
    assert result.answers["risk"]["selected"] == []
    assert result.answers["risk"]["custom"] == "my own view"
    assert result.answers["risk"]["text"] == "custom: my own view"


@pytest.mark.asyncio
async def test_user_question_cancel_returns_unanswered(monkeypatch):
    async def fake_wizard(self, specs):
        return None

    monkeypatch.setattr(v2_adapter.TerminalAdapter, "_run_question_wizard", fake_wizard)
    monkeypatch.setattr("sys.stdin", _TtyStdin())
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    result = await _frontend().request_user_questions(
        _invocation(
            "ask_user_question",
            {
                "questions": [
                    {
                        "id": "risk",
                        "question": "Risk level?",
                        "mode": "single",
                        "options": [{"id": "low", "label": "Low"}, {"id": "fast", "label": "Fast"}],
                    }
                ]
            },
        )
    )

    assert result.answered is False
    assert result.continue_graph is False

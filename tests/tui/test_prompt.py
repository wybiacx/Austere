import sys
from unittest.mock import AsyncMock

import pytest

from tui import prompt


@pytest.mark.asyncio
async def test_select_prompt_fallback_ignores_empty_input(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(prompt, "read_prompt", AsyncMock(side_effect=["", "f"]))

    result = await prompt.select_prompt(
        "select",
        [
            ("approve", "同意执行"),
            ("deny", "拒绝执行"),
            ("feedback", "拒绝并反馈"),
        ],
    )

    assert result == "feedback"
    assert prompt.read_prompt.await_count == 2


def test_build_select_prompt_app_uses_current_prompt_toolkit_api():
    app = prompt.build_select_prompt_app(
        "select",
        [
            ("approve", "同意执行"),
            ("deny", "拒绝执行"),
            ("feedback", "拒绝并反馈"),
        ],
    )

    assert app is not None


def test_make_prompt_session_with_shift_tab_binding():
    session = prompt.make_prompt_session()

    assert session is not None

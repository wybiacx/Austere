from __future__ import annotations

from austere.app.config import ROLE_PROMPT
from austere.core.prompts.catalog import RUNTIME_REMINDER_CONTRACT_PROMPT


def test_contract_present_in_react_prompt():
    assert RUNTIME_REMINDER_CONTRACT_PROMPT in ROLE_PROMPT
    assert "<runtime-reminder>" in RUNTIME_REMINDER_CONTRACT_PROMPT

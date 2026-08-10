from __future__ import annotations

from austere.app.config import ROLE_PROMPT
from austere.core.prompts.catalog import PLAN_SYSTEM_PROMPT, RUNTIME_REMINDER_CONTRACT_PROMPT


def test_contract_present_in_react_and_planner_prompts():
    assert RUNTIME_REMINDER_CONTRACT_PROMPT in ROLE_PROMPT
    assert RUNTIME_REMINDER_CONTRACT_PROMPT in PLAN_SYSTEM_PROMPT
    assert "<runtime-reminder>" in RUNTIME_REMINDER_CONTRACT_PROMPT

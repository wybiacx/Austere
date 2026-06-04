from __future__ import annotations

from austere.app.config import ROLE_PROMPT as APP_ROLE_PROMPT
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import (
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
    PLAN_SYSTEM_PROMPT,
    ROLE_PROMPT,
)
from austere.core.prompts.model import PromptLayer, PromptProfile
from austere.core.prompts.profiles import compact_profile, planner_profile, react_profile


def test_prompt_profile_layer_order_is_stable_by_priority_then_definition_order():
    profile = PromptProfile(
        name="ordered",
        layers=(
            PromptLayer(name="second", role="user", content="second", priority=10),
            PromptLayer(name="first", role="system", content="first", priority=0),
            PromptLayer(name="third-a", role="user", content="third a", priority=20),
            PromptLayer(name="third-b", role="user", content="third b", priority=20),
        ),
    )

    names = [layer.name for layer in PromptAssembler(profile).ordered_layers()]

    assert names == ["first", "second", "third-a", "third-b"]


def test_react_profile_renders_single_role_system_message():
    messages = PromptAssembler(react_profile()).render_profile_messages()

    assert messages == [{"role": "system", "content": ROLE_PROMPT}]
    assert APP_ROLE_PROMPT == ROLE_PROMPT


def test_compact_profile_renders_system_then_task_message():
    messages = PromptAssembler(compact_profile()).render_profile_messages()

    assert messages == [
        {"role": "system", "content": COMPACT_SYSTEM_PROMPT},
        {"role": "user", "content": COMPACT_TASK_MESSAGE},
    ]


def test_planner_profile_does_not_include_react_system_prompt():
    messages = PromptAssembler(planner_profile()).render_profile_messages()
    rendered = "\n".join(str(message.get("content") or "") for message in messages)

    assert messages == [{"role": "system", "content": PLAN_SYSTEM_PROMPT}]
    assert ROLE_PROMPT not in rendered

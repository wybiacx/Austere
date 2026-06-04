from __future__ import annotations

from austere.core.prompts.catalog import COMPACT_SYSTEM_PROMPT, COMPACT_TASK_MESSAGE, PLAN_SYSTEM_PROMPT, ROLE_PROMPT
from austere.core.prompts.model import PromptLayer, PromptProfile


def react_profile() -> PromptProfile:
    return PromptProfile(
        name="react",
        layers=(
            PromptLayer(
                name="react.role",
                role="system",
                content=ROLE_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.ROLE_PROMPT",
                tags=frozenset({"react", "identity"}),
            ),
        ),
        tags=frozenset({"react"}),
    )


def compact_profile() -> PromptProfile:
    return PromptProfile(
        name="compact",
        layers=(
            PromptLayer(
                name="compact.role",
                role="system",
                content=COMPACT_SYSTEM_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.COMPACT_SYSTEM_PROMPT",
                tags=frozenset({"compact", "identity"}),
            ),
            PromptLayer(
                name="compact.task",
                role="user",
                content=COMPACT_TASK_MESSAGE,
                priority=10,
                source="austere.core.prompts.catalog.COMPACT_TASK_MESSAGE",
                tags=frozenset({"compact", "task"}),
            ),
        ),
        tags=frozenset({"compact"}),
    )


def planner_profile() -> PromptProfile:
    return PromptProfile(
        name="planner",
        layers=(
            PromptLayer(
                name="planner.role",
                role="system",
                content=PLAN_SYSTEM_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.PLAN_SYSTEM_PROMPT",
                tags=frozenset({"planner", "identity"}),
            ),
        ),
        tags=frozenset({"planner"}),
    )

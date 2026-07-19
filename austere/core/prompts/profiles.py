from __future__ import annotations

from austere.core.prompts.catalog import (
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
    PLAN_SYSTEM_PROMPT,
    REACT_COMMUNICATION_PROMPT,
    REACT_ENGINEERING_WORKFLOW_PROMPT,
    REACT_EXECUTION_PROMPT,
    REACT_FINAL_ANSWER_PROMPT,
    REACT_IDENTITY_PROMPT,
    REACT_INTENT_HANDLING_PROMPT,
    REACT_REVIEW_PROMPT,
    REACT_SAFETY_PROMPT,
    REACT_TOOL_USE_PROMPT,
    REACT_TRUTH_AND_CONTEXT_PROMPT,
    SYSTEM_REMINDER_CONTRACT_PROMPT,
)
from austere.core.prompts.model import PromptLayer, PromptProfile


def react_profile() -> PromptProfile:
    return PromptProfile(
        name="react",
        layers=(
            PromptLayer(
                name="react.identity",
                role="system",
                content=REACT_IDENTITY_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.REACT_IDENTITY_PROMPT",
                tags=frozenset({"react", "identity"}),
            ),
            PromptLayer(
                name="react.communication",
                role="system",
                content=REACT_COMMUNICATION_PROMPT,
                priority=10,
                source="austere.core.prompts.catalog.REACT_COMMUNICATION_PROMPT",
                tags=frozenset({"react", "communication"}),
            ),
            PromptLayer(
                name="react.intent_handling",
                role="system",
                content=REACT_INTENT_HANDLING_PROMPT,
                priority=15,
                source="austere.core.prompts.catalog.REACT_INTENT_HANDLING_PROMPT",
                tags=frozenset({"react", "intent"}),
            ),
            PromptLayer(
                name="react.truth_and_context",
                role="system",
                content=REACT_TRUTH_AND_CONTEXT_PROMPT,
                priority=20,
                source="austere.core.prompts.catalog.REACT_TRUTH_AND_CONTEXT_PROMPT",
                tags=frozenset({"react", "truth"}),
            ),
            PromptLayer(
                name="react.system_reminders",
                role="system",
                content=SYSTEM_REMINDER_CONTRACT_PROMPT,
                priority=25,
                source="austere.core.prompts.catalog.SYSTEM_REMINDER_CONTRACT_PROMPT",
                tags=frozenset({"react", "system_reminders"}),
            ),
            PromptLayer(
                name="react.tool_use",
                role="system",
                content=REACT_TOOL_USE_PROMPT,
                priority=30,
                source="austere.core.prompts.catalog.REACT_TOOL_USE_PROMPT",
                tags=frozenset({"react", "tools"}),
            ),
            PromptLayer(
                name="react.execution",
                role="system",
                content=REACT_EXECUTION_PROMPT,
                priority=35,
                source="austere.core.prompts.catalog.REACT_EXECUTION_PROMPT",
                tags=frozenset({"react", "execution"}),
            ),
            PromptLayer(
                name="react.engineering_workflow",
                role="system",
                content=REACT_ENGINEERING_WORKFLOW_PROMPT,
                priority=40,
                source="austere.core.prompts.catalog.REACT_ENGINEERING_WORKFLOW_PROMPT",
                tags=frozenset({"react", "engineering"}),
            ),
            PromptLayer(
                name="react.review",
                role="system",
                content=REACT_REVIEW_PROMPT,
                priority=50,
                source="austere.core.prompts.catalog.REACT_REVIEW_PROMPT",
                tags=frozenset({"react", "review"}),
            ),
            PromptLayer(
                name="react.safety",
                role="system",
                content=REACT_SAFETY_PROMPT,
                priority=70,
                source="austere.core.prompts.catalog.REACT_SAFETY_PROMPT",
                tags=frozenset({"react", "safety"}),
            ),
            PromptLayer(
                name="react.final_answer",
                role="system",
                content=REACT_FINAL_ANSWER_PROMPT,
                priority=80,
                source="austere.core.prompts.catalog.REACT_FINAL_ANSWER_PROMPT",
                tags=frozenset({"react", "final_answer"}),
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

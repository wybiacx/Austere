from __future__ import annotations

from austere.core.prompts.catalog import (
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
    EXPLORER_BOUNDARIES_PROMPT,
    EXPLORER_IDENTITY_PROMPT,
    EXPLORER_METHOD_PROMPT,
    EXPLORER_REPORTING_PROMPT,
    EXPLORER_SAFETY_PROMPT,
    PLAN_SYSTEM_PROMPT,
    REACT_COMMUNICATION_PROMPT,
    REACT_DELIVERY_PROMPT,
    REACT_ENGINEERING_WORKFLOW_PROMPT,
    REACT_IDENTITY_PROMPT,
    REACT_PRINCIPLES_PROMPT,
    REACT_SAFETY_PROMPT,
    REACT_TOOL_USE_PROMPT,
    REACT_TURN_ENDING_PROMPT,
    RUNTIME_REMINDER_CONTRACT_PROMPT,
    TRUTH_AND_CONTEXT_PROMPT,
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
                name="react.principles",
                role="system",
                content=REACT_PRINCIPLES_PROMPT,
                priority=5,
                source="austere.core.prompts.catalog.REACT_PRINCIPLES_PROMPT",
                tags=frozenset({"react", "principles"}),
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
                name="react.delivery",
                role="system",
                content=REACT_DELIVERY_PROMPT,
                priority=15,
                source="austere.core.prompts.catalog.REACT_DELIVERY_PROMPT",
                tags=frozenset({"react", "delivery"}),
            ),
            PromptLayer(
                name="react.runtime_reminders",
                role="system",
                content=RUNTIME_REMINDER_CONTRACT_PROMPT,
                priority=25,
                source="austere.core.prompts.catalog.RUNTIME_REMINDER_CONTRACT_PROMPT",
                tags=frozenset({"react", "runtime_reminders"}),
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
                name="react.engineering_workflow",
                role="system",
                content=REACT_ENGINEERING_WORKFLOW_PROMPT,
                priority=40,
                source="austere.core.prompts.catalog.REACT_ENGINEERING_WORKFLOW_PROMPT",
                tags=frozenset({"react", "engineering"}),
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
                name="react.turn_ending",
                role="system",
                content=REACT_TURN_ENDING_PROMPT,
                priority=80,
                source="austere.core.prompts.catalog.REACT_TURN_ENDING_PROMPT",
                tags=frozenset({"react", "turn_ending"}),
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


def explorer_profile() -> PromptProfile:
    """Resident profile of the read-only exploration subagent runtime.

    Priorities use the react coordinate system so the instruction band
    (environment 52, project 55, tool guidance 58-59) lands between the
    reporting layer (30) and the safety layer (70), matching where the
    react profile places it."""
    return PromptProfile(
        name="explorer",
        layers=(
            PromptLayer(
                name="explorer.identity",
                role="system",
                content=EXPLORER_IDENTITY_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.EXPLORER_IDENTITY_PROMPT",
                tags=frozenset({"explorer", "identity"}),
            ),
            PromptLayer(
                name="explorer.truth",
                role="system",
                content=TRUTH_AND_CONTEXT_PROMPT,
                priority=5,
                source="austere.core.prompts.catalog.TRUTH_AND_CONTEXT_PROMPT",
                tags=frozenset({"explorer", "truth"}),
            ),
            PromptLayer(
                name="explorer.boundaries",
                role="system",
                content=EXPLORER_BOUNDARIES_PROMPT,
                priority=10,
                source="austere.core.prompts.catalog.EXPLORER_BOUNDARIES_PROMPT",
                tags=frozenset({"explorer", "boundaries"}),
            ),
            PromptLayer(
                name="explorer.method",
                role="system",
                content=EXPLORER_METHOD_PROMPT,
                priority=20,
                source="austere.core.prompts.catalog.EXPLORER_METHOD_PROMPT",
                tags=frozenset({"explorer", "method"}),
            ),
            PromptLayer(
                name="explorer.runtime_reminders",
                role="system",
                content=RUNTIME_REMINDER_CONTRACT_PROMPT,
                priority=25,
                source="austere.core.prompts.catalog.RUNTIME_REMINDER_CONTRACT_PROMPT",
                tags=frozenset({"explorer", "runtime_reminders"}),
            ),
            PromptLayer(
                name="explorer.reporting",
                role="system",
                content=EXPLORER_REPORTING_PROMPT,
                priority=30,
                source="austere.core.prompts.catalog.EXPLORER_REPORTING_PROMPT",
                tags=frozenset({"explorer", "reporting"}),
            ),
            PromptLayer(
                name="explorer.safety",
                role="system",
                content=EXPLORER_SAFETY_PROMPT,
                priority=70,
                source="austere.core.prompts.catalog.EXPLORER_SAFETY_PROMPT",
                tags=frozenset({"explorer", "safety"}),
            ),
        ),
        tags=frozenset({"explorer"}),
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

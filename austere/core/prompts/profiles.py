from __future__ import annotations

from austere.core.prompts.catalog import (
    AUSTERE_IDENTITY_PROMPT,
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
    TOOL_DENIAL_CONTRACT_PROMPT,
    TRUTH_AND_CONTEXT_PROMPT,
)
from austere.core.prompts.model import PromptLayer, PromptProfile

# Profile names with built-in semantics: react/explorer select resident
# factories, "compact" switches AdaptiveHistoryBuilder into flat-transcript
# mode, and planner is the in-session plan-mode surface. Custom (user-persona)
# profiles must not shadow any of them.
RESERVED_PROFILE_NAMES = frozenset({"react", "planner", "compact", "explorer"})


def react_profile() -> PromptProfile:
    return PromptProfile(
        name="react",
        layers=(
            PromptLayer(
                name="austere.identity",
                role="system",
                content=AUSTERE_IDENTITY_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.AUSTERE_IDENTITY_PROMPT",
                tags=frozenset({"framework", "identity"}),
            ),
            PromptLayer(
                name="react.identity",
                role="system",
                content=REACT_IDENTITY_PROMPT,
                priority=1,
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


def custom_profile(content: str, *, name: str = "custom", source: str = "") -> PromptProfile:
    """User-persona resident profile for the main surface.

    The framework identity remains fixed: every main surface is Austere, an
    interactive AI agent. The persona layer replaces the react role and its
    principles, communication, delivery, engineering workflow, and safety
    layers wholesale — a custom persona owns its own red lines. The remaining
    framework contract layers keep runtime reminders, tool-use policy, denial
    semantics, and turn endings.
    Priorities use the react coordinate system so the instruction band
    (environment 52, project 55, tool guidance 58-65) lands between the
    denial contract (32) and the turn-ending layer (80), matching where the
    react profile places it."""
    if not name or name in RESERVED_PROFILE_NAMES:
        raise ValueError(
            f"custom profile name {name!r} is empty or reserved; reserved names: {sorted(RESERVED_PROFILE_NAMES)}"
        )
    if not content.strip():
        raise ValueError("custom profile content is empty; a custom persona must provide its full static prompt")
    return PromptProfile(
        name=name,
        layers=(
            PromptLayer(
                name="austere.identity",
                role="system",
                content=AUSTERE_IDENTITY_PROMPT,
                priority=0,
                source="austere.core.prompts.catalog.AUSTERE_IDENTITY_PROMPT",
                tags=frozenset({"framework", "identity"}),
            ),
            PromptLayer(
                name="custom.persona",
                role="system",
                content=content,
                priority=1,
                source=source,
                tags=frozenset({"custom", "persona"}),
            ),
            PromptLayer(
                name="custom.runtime_reminders",
                role="system",
                content=RUNTIME_REMINDER_CONTRACT_PROMPT,
                priority=25,
                source="austere.core.prompts.catalog.RUNTIME_REMINDER_CONTRACT_PROMPT",
                tags=frozenset({"custom", "runtime_reminders"}),
            ),
            PromptLayer(
                name="custom.tool_use",
                role="system",
                content=REACT_TOOL_USE_PROMPT,
                priority=30,
                source="austere.core.prompts.catalog.REACT_TOOL_USE_PROMPT",
                tags=frozenset({"custom", "tools"}),
            ),
            PromptLayer(
                name="custom.tool_denials",
                role="system",
                content=TOOL_DENIAL_CONTRACT_PROMPT,
                priority=32,
                source="austere.core.prompts.catalog.TOOL_DENIAL_CONTRACT_PROMPT",
                tags=frozenset({"custom", "tools"}),
            ),
            PromptLayer(
                name="custom.turn_ending",
                role="system",
                content=REACT_TURN_ENDING_PROMPT,
                priority=80,
                source="austere.core.prompts.catalog.REACT_TURN_ENDING_PROMPT",
                tags=frozenset({"custom", "turn_ending"}),
            ),
        ),
        tags=frozenset({"custom"}),
    )


# The framework contract layers `custom_profile` pins around a user persona:
# the fixed Austere identity plus the reminder / tool-use / denial /
# turn-ending contracts. Derived from the factory itself (persona excluded) so
# the two can never drift, and compared as whole layers rather than by name —
# a name alone says nothing about what the model receives, so the contract is
# the rendered text, its role, and its position. Everything in these layers is
# persona-independent, which is what makes one snapshot valid for every preset.
CUSTOM_PROFILE_CONTRACT_LAYERS = tuple(
    layer for layer in custom_profile("persona placeholder").layers if "persona" not in layer.tags
)


def contract_layer_violations(profile: PromptProfile) -> tuple[str, ...]:
    """Contract layers a custom main-surface profile fails to carry verbatim.

    Empty = each contract layer appears exactly once, exactly as
    `custom_profile` emits it. Absent, blanked, re-worded, re-roled and
    re-prioritized all count the same way: what reaches the model differs from
    the contract. Exactly-once is part of it — a second layer under a contract
    name would leave the checked layer ambiguous (one validated, both
    rendered). Layers under other names are not this function's business: they
    are the persona's world, and the persona is user-owned by design."""
    violations = []
    for required in CUSTOM_PROFILE_CONTRACT_LAYERS:
        if [layer for layer in profile.layers if layer.name == required.name] != [required]:
            violations.append(required.name)
    return tuple(violations)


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

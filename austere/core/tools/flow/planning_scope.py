"""Planner tool-surface rules shared by context assembly and the executor.

Plan mode restricts the agent to a read-only tool surface. The same predicate
drives two enforcement points: the context layer lists only planner-visible
tools (the LLM never sees what it cannot call), and ``ToolExecutor`` denies
non-planner invocations while the plan-mode flag is active (defense in depth
for stale or hallucinated calls).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from austere.core.tools.contracts.provider import RiskLevel, ToolDefinition, ToolProvider

if TYPE_CHECKING:
    from austere.core.llm.messages import LLMToolSchema

PLAN_ALLOWED_RISKS = frozenset({RiskLevel.SAFE, RiskLevel.USER_INPUT, RiskLevel.READS_FS})


def is_planner_listable(definition: ToolDefinition) -> bool:
    # Listing keys on the STATIC risk so read tools whose resolver only escalates
    # out-of-scope access (e.g. read_file → DANGEROUS outside the workspace) stay
    # visible for ordinary in-scope reads. The escalated risk is enforced at
    # invocation by planner_resolved_risk, so a resolver alone never hides an
    # otherwise read-only tool.
    return definition.risk in PLAN_ALLOWED_RISKS and definition.planning.available


def planner_resolved_risk(definition: ToolDefinition, arguments: dict[str, Any]) -> RiskLevel:
    if definition.resolve_risk is not None:
        try:
            resolved = definition.resolve_risk(arguments)
        except Exception:
            # Fail closed (aligned with is_path_in_scope): a throwing resolver
            # must not fall back to the permissive static risk and slip an
            # unverified call past the planner's read-only guarantee.
            return RiskLevel.DANGEROUS
        if resolved is not None:
            return resolved
    return definition.risk


def planner_llm_tools(provider: ToolProvider) -> list[LLMToolSchema]:
    """Project the planner-visible tool schemas from a provider."""

    from austere.core.llm.messages import LLMToolSchema

    tools: list[LLMToolSchema] = []
    for definition in provider.list():
        if not is_planner_listable(definition):
            continue
        raw: dict[str, Any] = {}
        if definition.llm_options.strict is not None:
            raw["strict"] = definition.llm_options.strict
        tools.append(
            LLMToolSchema(
                name=definition.name,
                description=definition.description,
                input_schema=definition.schema,
                raw=raw,
            )
        )
    return tools

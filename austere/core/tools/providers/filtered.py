from __future__ import annotations

import inspect
from dataclasses import dataclass

from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.provider import (
    RiskLevel,
    ToolDefinition,
    ToolProvider,
    closable_provider,
    preflight_provider,
    previewable_provider,
)
from austere.core.tools.contracts.result import ToolResult


@dataclass(frozen=True)
class ToolSelection:
    """Declarative subset of an agent's tool surface.

    Two orthogonal dimensions, both must pass for a tool to survive, ``deny``
    always wins over ``allow``:

    - name: ``allow_names`` (None = no name allow-list) and ``deny_names``.
    - risk: ``allow_risks`` (None = no risk allow-list) and ``deny_risks``,
      matched against the tool's *static* ``ToolDefinition.risk``.

    Filtering happens at the listing layer (see FilteredToolProvider): a removed
    tool never reaches the LLM's tool list, so the model cannot call it. This is
    the intended way to run headless without interactive tools (e.g. drop
    ``ask_user_question``, whose USER_INPUT flow would otherwise stall a run).
    """

    allow_names: frozenset[str] | None = None
    deny_names: frozenset[str] = frozenset()
    allow_risks: frozenset[RiskLevel] | None = None
    deny_risks: frozenset[RiskLevel] = frozenset()

    def is_empty(self) -> bool:
        return (
            self.allow_names is None
            and not self.deny_names
            and self.allow_risks is None
            and not self.deny_risks
        )

    def allows_name_risk(self, name: str, risk: RiskLevel) -> bool:
        """Listing predicate on (name, static risk).

        Because FilteredToolProvider filters on the *static* declared risk,
        this lets callers predict whether a known first-party tool would be
        listed without needing a ToolDefinition or a constructed provider
        (e.g. deriving execution-environment prompt facts at bundle-resolve
        time, before the executor exists).
        """
        if name in self.deny_names:
            return False
        if self.allow_names is not None and name not in self.allow_names:
            return False
        if risk in self.deny_risks:
            return False
        if self.allow_risks is not None and risk not in self.allow_risks:
            return False
        return True

    def allows(self, definition: ToolDefinition) -> bool:
        # Filter on the declared static risk. Tools with a dynamic ``resolve_risk``
        # are matched on their base ``risk`` here (the resolver runs later, at
        # invocation policy time); name-based filtering is exact for those.
        return self.allows_name_risk(definition.name, definition.risk)


class FilteredToolProvider(ToolProvider):
    """Owning wrapper that restricts an inner provider to a ToolSelection.

    Unlike the planner's read-only view, this replaces the runtime's canonical
    ``provider``, so it owns the wrapped provider's lifecycle and delegates
    ``preview`` / ``preflight`` / ``close`` — dropping them would regress the
    approval preview channel and leak MCP subprocesses.
    """

    def __init__(
        self,
        inner: ToolProvider,
        selection: ToolSelection,
        *,
        exempt_names: frozenset[str] = frozenset(),
    ):
        self.inner = inner
        self.selection = selection
        # Names that bypass the selection entirely (list AND invoke). Used for
        # tools whose absence would deadlock a mode the runtime can enter —
        # e.g. exit_plan_mode: a selection that filtered it out would leave
        # plan mode with no model-usable exit.
        self.exempt_names = exempt_names

    def _allows(self, definition: ToolDefinition) -> bool:
        return definition.name in self.exempt_names or self.selection.allows(definition)

    def list(self) -> list[ToolDefinition]:
        return [d for d in self.inner.list() if self._allows(d)]

    async def invoke(self, name: str, arguments: dict) -> ToolResult:
        # Backstop: the LLM should never see a filtered tool, but deny defensively
        # if something invokes one directly.
        if name not in {d.name for d in self.list()}:
            return ToolResult(
                status="denied",
                text=f"Tool '{name}' is disabled by tool selection.",
            )
        return await self.inner.invoke(name, arguments)

    async def preview(self, name: str, arguments: dict) -> ToolPreview | None:
        previewable = previewable_provider(self.inner)
        if previewable is None:
            return None
        return await previewable.preview(name, arguments)

    async def preflight(self, name: str, arguments: dict) -> ToolPreflight | None:
        preflightable = preflight_provider(self.inner)
        if preflightable is None:
            return None
        return await preflightable.preflight(name, arguments)

    async def close(self) -> None:
        closable = closable_provider(self.inner)
        if closable is None:
            return
        result = closable.close()
        if inspect.isawaitable(result):
            await result

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from austere.core.tools.contracts.preview import ToolPreflight, ToolPreview
from austere.core.tools.contracts.result import ToolResult


class RiskLevel(StrEnum):
    SAFE = "safe"
    USER_INPUT = "user_input"
    READS_FS = "reads_fs"
    WRITES_FS = "writes_fs"
    RUNS_CODE = "runs_code"
    NETWORK = "network"
    DANGEROUS = "dangerous"


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    schema: dict[str, Any]
    risk: RiskLevel = RiskLevel.SAFE
    provider: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    resolve_risk: Callable[[dict[str, Any]], RiskLevel | None] | None = None
    resolver_only_args: frozenset[str] = frozenset()


class ToolProvider(Protocol):
    def list(self) -> list[ToolDefinition]: ...

    async def invoke(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...


@runtime_checkable
class PreviewableToolProvider(Protocol):
    async def preview(self, name: str, arguments: dict[str, Any]) -> ToolPreview | None: ...


@runtime_checkable
class PreflightToolProvider(Protocol):
    async def preflight(self, name: str, arguments: dict[str, Any]) -> ToolPreflight | None: ...


@runtime_checkable
class ClosableToolProvider(Protocol):
    async def close(self) -> None: ...


def previewable_provider(provider: object) -> PreviewableToolProvider | None:
    return provider if isinstance(provider, PreviewableToolProvider) else None


def preflight_provider(provider: object) -> PreflightToolProvider | None:
    return provider if isinstance(provider, PreflightToolProvider) else None


def closable_provider(provider: object) -> ClosableToolProvider | None:
    return provider if isinstance(provider, ClosableToolProvider) else None

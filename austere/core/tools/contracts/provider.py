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
    # Controls the lifecycle of tasks/processes the run itself started (e.g.
    # stopping a run_in_background task). Zero-approval under the default
    # policy, but NOT read-only: it has irreversible side effects, so it is
    # surfaced by rollback side-effect audits.
    MANAGES_PROCESS = "manages_process"
    WRITES_FS = "writes_fs"
    RUNS_CODE = "runs_code"
    NETWORK = "network"
    DANGEROUS = "dangerous"


class RiskReason(StrEnum):
    OUTSIDE_WORKSPACE = "outside_workspace"
    GIT_METADATA = "git_metadata"


@dataclass(frozen=True)
class RiskResolution:
    risk: RiskLevel
    reason: RiskReason | None = None
    target: str = ""


class ToolCategory(StrEnum):
    USER_QUESTION = "user_question"
    WEB = "web"
    FILESYSTEM = "filesystem"
    EXECUTION = "execution"
    GIT = "git"
    BUILTIN = "builtin"
    MCP = "mcp"
    SUBAGENT = "subagent"
    # Tools the embedding application registered (SDK tools= / Host host_tools).
    HOST = "host"


class OutputPersistenceKind(StrEnum):
    INLINE = "inline"
    FOREGROUND = "foreground"
    BACKGROUND = "background"
    WEB_FETCH = "web_fetch"


@dataclass(frozen=True)
class ToolOutputHandling:
    persistence: OutputPersistenceKind = OutputPersistenceKind.INLINE


@dataclass(frozen=True)
class ToolLLMOptions:
    strict: bool | None = None


@dataclass(frozen=True)
class ToolProviderInfo:
    source: str = ""
    server: str = ""


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    schema: dict[str, Any]
    risk: RiskLevel = RiskLevel.SAFE
    provider: str = ""
    category: ToolCategory | None = None
    output_handling: ToolOutputHandling = field(default_factory=ToolOutputHandling)
    llm_options: ToolLLMOptions = field(default_factory=ToolLLMOptions)
    provider_info: ToolProviderInfo = field(default_factory=ToolProviderInfo)
    provider_metadata: dict[str, Any] = field(default_factory=dict)
    resolve_risk: Callable[[dict[str, Any]], RiskLevel | RiskResolution | None] | None = None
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

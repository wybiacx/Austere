from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from austere.core.artifacts import Artifact, ArtifactRef


@dataclass(frozen=True)
class PersistedToolOutput:
    path: str
    uri: str
    chars: int
    sha256: str


@dataclass(frozen=True)
class OutputTruncation:
    line: int
    column: int
    continue_read_offset: int


@dataclass(frozen=True)
class ToolResultOutput:
    full_text: str | None = None
    background_status: str | None = None
    source_truncated: bool = False
    context_truncated: bool = False
    visible_output_chars: int | None = None
    persisted: PersistedToolOutput | None = None
    truncation: OutputTruncation | None = None
    persist_error: str = ""


class FilesystemEffectKind(StrEnum):
    TRACKED = "tracked"
    NO_CHANGE = "no_change"
    MEMORY_MUTATION = "memory_mutation"
    TRACKING_FAILED = "tracking_failed"
    # An out-of-scope (outside-workspace) write that deliberately records NO
    # content-based rollback: approving the write does not imply consent to
    # persist the target's prior bytes into the run store. a rollback surfaces it
    # as a non-auto-reversible unknown side effect.
    UNTRACKED = "untracked"


@dataclass(frozen=True)
class FilesystemEffect:
    kind: FilesystemEffectKind
    path: str = ""
    reason: str = ""


class ToolTerminationKind(StrEnum):
    CANCELED = "canceled"
    SKIPPED_AFTER_DENIAL = "skipped_after_denial"
    INTERRUPTED_AFTER_START = "interrupted_after_start"
    UNKNOWN_AFTER_CRASH = "unknown_after_crash"
    USER_QUESTION_UNANSWERED = "user_question_unanswered"


@dataclass(frozen=True)
class ToolTermination:
    kind: ToolTerminationKind
    reason: str = ""
    canceled_by: str = ""


@dataclass
class ToolResult:
    status: Literal["ok", "error", "denied", "timeout"]
    text: str = ""
    data: Any = None
    artifacts: list[Artifact | ArtifactRef] = field(default_factory=list)
    error: str | None = None
    exit_code: int | None = None
    duration_ms: int = 0
    output: ToolResultOutput = field(default_factory=ToolResultOutput)
    filesystem_effect: FilesystemEffect | None = None
    termination: ToolTermination | None = None
    # Provider-level protocol metadata (reserved for third-party providers,
    # e.g. MCP result metadata): persisted with the observation and copied
    # into the LLM projection's message metadata. Not for UI payloads — those
    # belong on display_metadata below.
    provider_metadata: dict[str, Any] = field(default_factory=dict)
    # Tool-specific UI display payload (e.g. exit_plan_mode's approved plan
    # under "plan_document"): persisted with the observation and carried on
    # completed events and replay payloads for rendering. Display-only — like
    # display_diff, the LLM projection (tool_observation_to_llm_message)
    # deliberately drops it.
    display_metadata: dict[str, Any] = field(default_factory=dict)
    # Human-facing diff of a mutating tool's change (unified diff), for display
    # rendering only. Deliberately kept OUT of the LLM projection (never read by
    # tool_observation_to_llm_message) — the diff is redundant noise for the
    # model, which authored the edit and does not need it echoed back — but IS
    # persisted (history observation + journal record + completed event) so live
    # and resume/replay both show the change. Empty when there is no diff (new
    # file, out-of-scope write).
    display_diff: str = ""
    # Control-flow request: stop the current tool batch after this call; the
    # tool node cancels the remaining calls in the batch. Transient — consumed
    # within the batch and intentionally not persisted by the snapshot codec.
    stop_batch: bool = False
    # Execution-time UI source, consumed by ToolResultPreparer before either
    # result projection is published. Never serialized or sent to the model.
    full_display_diff: str | None = None

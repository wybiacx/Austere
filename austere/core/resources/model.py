from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class ResourceCapability(StrEnum):
    READ_TEXT = "read_text"
    LIST = "list"
    SEARCH_TEXT = "search_text"
    WRITE_TEXT = "write_text"
    METADATA = "metadata"


class ResourceError(ValueError):
    """Raised when an austere:// resource cannot be parsed or resolved."""


@dataclass(frozen=True)
class ResourceRef:
    uri: str
    namespace: str
    scope: str
    name: str
    path: str | None = None


@dataclass(frozen=True)
class ResolvedResource:
    uri: str
    kind: str
    readonly: bool
    path: Path | None = None

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any


@dataclass(frozen=True)
class GraphMetadata:
    cwd: str = ""
    workspaces: tuple[str, ...] = ()
    plan_mode: bool = False
    tool_mode: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.cwd, str):
            raise TypeError("GraphMetadata.cwd must be a str")
        if not isinstance(self.workspaces, tuple):
            raise TypeError("GraphMetadata.workspaces must be a tuple[str, ...]")
        if not all(isinstance(path, str) for path in self.workspaces):
            raise TypeError("GraphMetadata.workspaces must contain only str values")
        if not isinstance(self.plan_mode, bool):
            raise TypeError("GraphMetadata.plan_mode must be a bool")
        if not isinstance(self.tool_mode, str):
            raise TypeError("GraphMetadata.tool_mode must be a str")

    @classmethod
    def from_dict(cls, metadata: dict[str, Any] | None) -> GraphMetadata:
        """Decode current-schema graph metadata from the JSON persistence boundary."""
        if metadata is None:
            return cls()
        if not isinstance(metadata, dict):
            raise TypeError("GraphMetadata.from_dict() requires a dict or None")
        allowed = {field.name for field in fields(cls)}
        # Graph metadata is strict; forward compatibility is gated by snapshot schema version bumps.
        unknown = set(metadata) - allowed
        if unknown:
            keys = ", ".join(sorted(unknown))
            raise TypeError(f"unknown GraphMetadata field(s): {keys}")
        cwd = metadata.get("cwd", "")
        workspaces = metadata.get("workspaces", ())
        plan_mode = metadata.get("plan_mode", False)
        tool_mode = metadata.get("tool_mode", "")
        if not isinstance(cwd, str):
            raise TypeError("GraphMetadata.cwd must be a str")
        if isinstance(workspaces, list):
            workspaces = tuple(workspaces)
        if not isinstance(workspaces, tuple):
            raise TypeError("GraphMetadata.workspaces must be a list or tuple")
        if not all(isinstance(path, str) for path in workspaces):
            raise TypeError("GraphMetadata.workspaces must contain only str values")
        if not isinstance(plan_mode, bool):
            raise TypeError("GraphMetadata.plan_mode must be a bool")
        if not isinstance(tool_mode, str):
            raise TypeError("GraphMetadata.tool_mode must be a str")
        return cls(cwd=cwd, workspaces=workspaces, plan_mode=plan_mode, tool_mode=tool_mode)

    def to_dict(self) -> dict[str, Any]:
        metadata: dict[str, Any] = {}
        if self.cwd:
            metadata["cwd"] = self.cwd
        if self.workspaces:
            metadata["workspaces"] = list(self.workspaces)
        if self.plan_mode:
            metadata["plan_mode"] = True
        if self.tool_mode:
            metadata["tool_mode"] = self.tool_mode
        return metadata


def require_graph_metadata(metadata: GraphMetadata | None, *, owner: str = "graph metadata") -> GraphMetadata:
    if metadata is None:
        return GraphMetadata()
    if isinstance(metadata, GraphMetadata):
        return metadata
    if isinstance(metadata, dict):
        raise TypeError(f"{owner} must be GraphMetadata, not dict")
    raise TypeError(f"{owner} must be GraphMetadata or None")

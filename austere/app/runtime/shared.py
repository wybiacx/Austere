"""runtime 包内共享的常量与小 helper（无状态叶子模块）。

只放被多个子模块共用、且不属于任何单一职责簇的内容；单簇私有的
常量随簇所在模块存放。
"""

from __future__ import annotations

from austere.core.tools.contracts.result import ToolResult

# Node ids of the removed plan-review subgraph. Legacy snapshots paused inside
# it have no node to resume in the collapsed graph; loading them degrades to
# not-resumable instead of crashing the engine on an unknown node.
REMOVED_PLAN_NODES = frozenset({"plan_enter", "plan_draft", "plan_tools", "plan_review"})

RESUME_GRAPH_KEY = "resume_graph"
_LEGACY_ACTIVE_GRAPH_KEY = "active_graph"
MANUAL_COMPACT_GRAPH = "manual_compact"


def _approved_file_from_result(result: ToolResult | None) -> str:
    data = result.data if result is not None else None
    name = data.get("approved_file") if isinstance(data, dict) else ""
    return name if isinstance(name, str) else ""

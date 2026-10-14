"""runtime 包内共享的常量与小 helper（无状态叶子模块）。

只放被多个服务共用、且不属于任何单一服务的内容；单个服务私有的
常量随服务所在模块存放。
"""

from __future__ import annotations

from austere.core.context.history_metadata import HistoryMetadata
from austere.core.runtime.run import Run
from austere.core.tools.contracts.result import ToolResult

# Node ids of the removed plan-review subgraph. Legacy snapshots paused inside
# it have no node to resume in the collapsed graph; loading them degrades to
# not-resumable instead of crashing the engine on an unknown node.
REMOVED_PLAN_NODES = frozenset({"plan_enter", "plan_draft", "plan_tools", "plan_review"})


def _approved_file_from_result(result: ToolResult | None) -> str:
    data = result.data if result is not None else None
    name = data.get("approved_file") if isinstance(data, dict) else ""
    return name if isinstance(name, str) else ""


def pending_tool_node_id(run: Run) -> str:
    """Node the run's pending tool calls belong to (synthetic results attach here)."""
    return run.state.current_node or "tools"


def pending_tool_metadata(run: Run, node_id: str) -> HistoryMetadata:
    return HistoryMetadata(
        node_id=node_id,
        run_id=run.id,
        synthetic=True,
        plan_internal=node_id == "plan_tools",
    )

"""手动摘要压缩的输入边界与执行入口。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from austere.app.runtime.shared import MANUAL_COMPACT_GRAPH, RESUME_GRAPH_KEY
from austere.core.runtime.compaction_state import clear_compact_completed
from austere.core.runtime.run import Run
from austere.core.runtime.turn_state import enter_manual_compact

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2


def begin_manual_compact(rt: AgentRuntimeV2) -> Run:
    rt._manual_compact_input_boundary()
    enter_manual_compact(rt.run.state)
    rt.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    return rt.run


def manual_compact_input_boundary(rt: AgentRuntimeV2) -> None:
    # /compact 也是用户输入边界:未决工具调用不能活过摘要后被 /resume 执行。
    rt._cancel_pending_tool_calls_before_new_input("manual /compact requested before pending tool execution completed")
    clear_compact_completed(rt.run.state)
    rt.force_compact = False

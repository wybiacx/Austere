"""手动压缩簇（/compact 分级）：输入边界清理、第一级淘汰与分级判定。

跨簇调用（``rt._cancel_pending_tool_calls_before_new_input`` /
``rt.checkpoint_run`` / ``rt.build_context_builders`` /
``rt.clear_resume_graph``）走实例方法，保持测试可拦截。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from austere.app.runtime.shared import MANUAL_COMPACT_GRAPH, RESUME_GRAPH_KEY
from austere.core.context import TiktokenCounter
from austere.core.context.eviction import (
    EvictionRecord,
    apply_evictions,
    propose_eviction,
    stub_token_saving,
)
from austere.core.context.history_metadata import HistoryMetadata
from austere.core.orchestration.nodes.context_gate_node import COMPACT_COMPLETED_KEY
from austere.core.runtime.human import clear_human_state, is_awaiting_human, mark_awaiting_human
from austere.core.runtime.plan import plan_entry_used
from austere.core.runtime.run import Run

if TYPE_CHECKING:
    from austere.app.runtime.core import AgentRuntimeV2


@dataclass(frozen=True)
class ManualCompactTier:
    """手动 /compact 第一级(工具结果淘汰)的战果与分级判定。"""

    record: EvictionRecord | None  # None = 无合格候选
    skip_llm: bool  # 淘汰后已在 trigger 之内,LLM 压缩可跳过
    # 淘汰后 llm 投影的估算 token 数。skip 路径不产生 context step,
    # /stats 要到下一轮才刷新,战果文案里直接带上这个数。
    context_tokens: int = 0


def begin_manual_compact(rt: AgentRuntimeV2) -> Run:
    rt._manual_compact_input_boundary()
    rt.run.state.done = False
    clear_human_state(rt.run.state)
    rt.run.state.current_node = "compact"
    rt.run.state.data[RESUME_GRAPH_KEY] = MANUAL_COMPACT_GRAPH
    return rt.run


def manual_compact_input_boundary(rt: AgentRuntimeV2) -> bool:
    """/compact 的用户输入边界:取消未决工具调用、清陈旧压缩标志。

    /compact 不只是压缩命令,也是一次用户输入边界——分级 skip 路径不跑
    compact 图,也必须执行这段清理,否则被中断 turn 的 pending 工具调用
    会活过一次"成功"的 /compact,被之后的裸 /resume 真正执行。幂等:
    分级后落到图路径时 begin_manual_compact 再跑一次也安全。
    返回是否改动了持久化运行状态——skip 路径据此决定 checkpoint
    (USER_STOP_REQUESTED 是瞬态键,不计入)。
    """
    had_pending = bool(rt.run.state.pending_tool_calls)
    had_completed_flag = COMPACT_COMPLETED_KEY in rt.run.state.data
    # _cancel_pending_tool_calls_before_new_input 顺带清掉的
    # plan_enter_used_this_turn 也是持久化键,同样计入。
    had_plan_entry_flag = plan_entry_used(rt.run.state)
    reason = rt._cancel_pending_tool_calls_before_new_input(
        "manual /compact requested before pending tool execution completed"
    )
    rt.run.state.data.pop(COMPACT_COMPLETED_KEY, None)
    rt.force_compact = False
    return had_pending or had_completed_flag or had_plan_entry_flag or reason is not None


async def manual_compact_first_tier(rt: AgentRuntimeV2) -> ManualCompactTier | None:
    """手动 /compact 的第一级:输入边界清理、全量淘汰合格工具结果,
    再判定是否还需要 LLM 压缩。

    与自动路径不同,手动淘汰无当前 turn 豁免(覆盖范围与全量压缩一致)。
    token 计数关闭(token_budget <= 0)时返回 None:分级不可用,调用方
    保持旧的直接全量压缩行为(输入边界清理由 begin_manual_compact 执行)。
    skip_llm 表示淘汰后投影已在 trigger 之内,LLM 压缩可以跳过。
    """
    if rt.token_budget <= 0:
        return None
    boundary_changed = rt._manual_compact_input_boundary()
    position_consumed = False
    if not is_awaiting_human(rt.run.state):
        # /compact 消费被中断 turn 的执行位置,并统一到与图路径一致的
        # human 等待终态(旧 /compact 必经 compact→human,从不保留可恢复
        # 位置;/runs 也始终显示 waiting)。否则停在 llm/gate/compact 的
        # 旧轮次会活过一次"成功"的 /compact,被裸 /resume 继续执行——
        # 包括残留 manual_compact resume 指针时,去跑一次刚被告知已
        # 跳过的全量压缩。
        position_consumed = True
        rt.run.state.current_node = "human"
        mark_awaiting_human(rt.run.state)
        rt.clear_resume_graph()
    record = _apply_manual_eviction(rt)
    if record is not None or boundary_changed or position_consumed:
        # 跳过 LLM 时没有 engine checkpoint 会跑:标记、合成的 denied
        # 观察、弹掉的陈旧标志与被消费的执行位置都要在这里落盘,否则
        # 重启载回快照会复活旧状态。
        rt.checkpoint_run(rt.run)
    llm_context, _ = rt.build_context_builders()
    window = await llm_context.build(rt.run.history, node_id="gate", run_id=rt.run.id)
    report = window.truncation_report
    overflow = report.overflow_tokens if report else 0
    # 用户看到的 "context is now ~N tokens" 取校准口径(有锚时);skip 判据
    # 只看 overflow 符号,单位无关。
    context_tokens = window.calibrated_tokens if window.calibrated_tokens is not None else window.estimated_tokens
    return ManualCompactTier(record=record, skip_llm=overflow <= 0, context_tokens=context_tokens)


def _apply_manual_eviction(rt: AgentRuntimeV2) -> EvictionRecord | None:
    history = rt.run.history
    latest = history.latest_summary()
    raw_items = history.items_after(latest.id) if latest else history.items()
    # 先应用已有标记:已 stub 条目不再合格,floor 只会单调后移。
    items = apply_evictions(list(raw_items))
    counter = TiktokenCounter()

    def saving(item) -> int:
        return stub_token_saving(item, lambda messages: counter.count(messages, include_image_payload=False))

    record = propose_eviction(
        items,
        saving_for=saving,
        current_tokens=0,
        target_tokens=None,  # 无水位:淘汰全部合格候选
        reason="manual",
    )
    if record is None:
        return None
    history.append_eviction(record.to_content(), metadata=HistoryMetadata(run_id=rt.run.id))
    return record

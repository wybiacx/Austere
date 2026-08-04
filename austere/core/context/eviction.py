"""投影期工具结果淘汰(microcompaction)的纯函数层。

第一级压缩:撞线时把陈旧的大块工具结果在 LLM 投影中替换成
"一行摘要 + 找回路径"的 stub,零 LLM 成本。淘汰决策落地为 history 里的
EVICTION 标记(HistoryItemKind.EVICTION,content 为 EvictionRecord dict),
apply 是不碰 token 计数的纯函数——决策一次、精确重放,不依赖分词器跨版本
稳定。history/journal/回放保留完整数据,淘汰只作用于投影。

注意:标记只由 AdaptiveHistoryBuilder 系的投影应用(llm 投影与 compact
flat transcript)。FullHistoryBuilder / full_history_llm_messages 仍投影
原文——嵌入方换用这类 builder 会静默忽略标记,结果是投影更大而非信息
丢失(标记也只会在 adaptive 流程里落地)。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from austere.core.context.history_store import HistoryItem, HistoryItemKind
from austere.core.llm.messages import LLMMessage, tool_observation_to_llm_message
from austere.core.tools.contracts.observation import ToolObservation

__all__ = [
    "EVICTION_MIN_CHARS",
    "EVICTION_WATERMARK_RATIO",
    "EvictionRecord",
    "apply_evictions",
    "is_eviction_eligible",
    "propose_eviction",
    "stub_token_saving",
    "stub_tool_observation",
]

# 合格线只看 result.text 字符数(不依赖分词器):小而承重的结果
# (ask_user_question 回答、审批结论等)天然受保护。刻意不计 artifact
# summary 行——stub 也只替换 result.text、保留 artifact 行,线和替换量
# 同一口径,stub 后必然跌破合格线(flip-once 的结构性来源);若计入
# artifact 行,artifact 撑线的条目 stub 后仍合格、stub 投影反而更大。
EVICTION_MIN_CHARS = 2000

# 撞线后淘汰到 trigger 的这个比例(滞后水位):留出余量,避免
# "刚淘汰又撞线"导致每 turn 前缀突变、prompt cache 命中率被打穿。
EVICTION_WATERMARK_RATIO = 0.75

_ARGS_PREVIEW_MAX_CHARS = 120


@dataclass(frozen=True)
class EvictionRecord:
    """EVICTION 标记的 content。

    floor 必须显式记录:自动淘汰到水位即停,floor 落在历史中途,
    不能用标记自身的位置推断。
    """

    floor_item_id: str
    reason: Literal["auto", "manual"]
    evicted_count: int
    tokens_saved: int

    def to_content(self) -> dict[str, Any]:
        return {
            "floor_item_id": self.floor_item_id,
            "reason": self.reason,
            "evicted_count": self.evicted_count,
            "tokens_saved": self.tokens_saved,
        }

    @classmethod
    def from_content(cls, content: Any) -> EvictionRecord | None:
        """容错解析持久化回读的标记 content;不可解析时返回 None(fail-closed)。"""
        if not isinstance(content, dict):
            return None
        floor = content.get("floor_item_id")
        reason = content.get("reason")
        if not isinstance(floor, str) or not floor or reason not in ("auto", "manual"):
            return None
        count = content.get("evicted_count")
        saved = content.get("tokens_saved")
        return cls(
            floor_item_id=floor,
            reason=reason,
            evicted_count=count if isinstance(count, int) else 0,
            tokens_saved=saved if isinstance(saved, int) else 0,
        )


def is_eviction_eligible(item: HistoryItem) -> bool:
    if item.kind != HistoryItemKind.TOOL_RESULT:
        return False
    observation = item.content
    if not isinstance(observation, ToolObservation):
        return False
    return len(observation.result.text) >= EVICTION_MIN_CHARS


def stub_tool_observation(observation: ToolObservation) -> ToolObservation:
    """产出投影用 stub:确定性(无时间戳),配对字段与消息形状不破坏。

    只替换 result.text;tool_call_id、metadata、status、artifacts
    (summary 行经 tool_observation_content 保留)全部不变。
    """
    result = observation.result
    header = f"[tool result evicted from context] {observation.tool_name}({_args_preview(observation.arguments)})"
    detail = f"status={result.status}"
    if result.exit_code is not None:
        detail += f" exit_code={result.exit_code}"
    detail += f" original_chars={len(result.text)}"
    persisted = result.output.persisted
    if persisted is not None:
        recovery = f"Full output preserved at {persisted.uri} — use read_file to retrieve it."
    else:
        recovery = (
            "Output no longer in context. If the content is genuinely needed again, "
            "re-run the tool or re-read the source."
        )
    stub_text = "\n".join((header, detail, recovery))
    return replace(observation, result=replace(result, text=stub_text))


def apply_evictions(items: Sequence[HistoryItem]) -> list[HistoryItem]:
    """按范围内最新 EVICTION 标记 stub floor 及之前的所有合格条目。

    纯函数:不 mutate 传入条目,stub 通过 dataclasses.replace 产出新对象。
    floor 不在范围内(已随 summary 出范围等)时 fail-closed 原样返回。
    flip-once 是结构性的:已 stub 条目的 result.text 低于合格线,后续标记的
    floor 只会更靠后,被 stub 的条目不会复活。
    """
    items = list(items)
    record: EvictionRecord | None = None
    for item in items:
        if item.kind == HistoryItemKind.EVICTION:
            parsed = EvictionRecord.from_content(item.content)
            if parsed is not None:
                record = parsed
    if record is None:
        return items
    floor_index: int | None = None
    for index, item in enumerate(items):
        if item.id == record.floor_item_id:
            floor_index = index
            break
    if floor_index is None:
        return items
    for index in range(floor_index + 1):
        item = items[index]
        if is_eviction_eligible(item):
            items[index] = replace(item, content=stub_tool_observation(item.content))
    return items


def propose_eviction(
    items: Sequence[HistoryItem],
    *,
    saving_for: Callable[[HistoryItem], int],
    current_tokens: int,
    target_tokens: int | None,
    exempt_from_index: int | None = None,
    reason: Literal["auto", "manual"] = "auto",
) -> EvictionRecord | None:
    """oldest-first 试算:选出使估算降到 target_tokens 以下的最小 floor。

    候选是 exempt_from_index 之前(当前 turn 豁免;None 表示无豁免)的合格
    条目。target 到不了时 floor 落在最后一个候选(淘汰所有合格条目);
    target_tokens=None 表示无水位、直接淘汰全部候选(manual 全量语义)。
    无候选返回 None。apply 会 stub floor 及之前的所有合格条目,与此处的
    累计口径一致。
    """
    saved = 0
    count = 0
    floor_item_id: str | None = None
    for index, item in enumerate(items):
        if exempt_from_index is not None and index >= exempt_from_index:
            break
        if not is_eviction_eligible(item):
            continue
        saved += saving_for(item)
        count += 1
        floor_item_id = item.id
        if target_tokens is not None and current_tokens - saved <= target_tokens:
            break
    if floor_item_id is None:
        return None
    return EvictionRecord(
        floor_item_id=floor_item_id,
        reason=reason,
        evicted_count=count,
        tokens_saved=saved,
    )


def stub_token_saving(item: HistoryItem, count: Callable[[list[LLMMessage]], int]) -> int:
    """stub 替换该条目可省下的投影 token 数(原投影 - stub 投影,下限 0)。

    auto 试算(builder)与 manual 全量淘汰(runtime)共用,保证两条路径的
    tokens_saved 口径一致。
    """
    original = tool_observation_to_llm_message(item.content)
    stubbed = tool_observation_to_llm_message(stub_tool_observation(item.content))
    return max(count([original]) - count([stubbed]), 0)


def _args_preview(arguments: dict[str, Any]) -> str:
    try:
        preview = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        preview = repr(arguments)
    if len(preview) > _ARGS_PREVIEW_MAX_CHARS:
        preview = preview[: _ARGS_PREVIEW_MAX_CHARS - 1] + "…"
    return preview

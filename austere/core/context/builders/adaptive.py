from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace

from austere.core.context.builders.base import ContextBuilder
from austere.core.context.calibration import CalibrationAnchor
from austere.core.context.eviction import (
    EVICTION_EXEMPT_TAIL_RATIO,
    EVICTION_WATERMARK_RATIO,
    EvictionRecord,
    apply_evictions,
    exempt_tail_boundary,
    propose_eviction,
    stub_token_saving,
)
from austere.core.context.history_store import HistoryItem, HistoryItemKind, HistoryStore
from austere.core.context.token_counter import TOKEN_ESTIMATOR_VERSION, TokenCounter
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.history_compatibility import compatible_history_message
from austere.core.llm.messages import (
    ContentBlock,
    ImageBlock,
    LLMMessage,
    LLMToolSchema,
    TextBlock,
    image_block_ref,
    llm_message_text,
    merge_marker_into_blocks,
    tool_observation_to_llm_message,
)
from austere.core.prompts.assembler import PromptAssembler
from austere.core.prompts.catalog import COMPACT_SYSTEM_PROMPT, COMPACT_TASK_MESSAGE, SUMMARY_HEADER
from austere.core.prompts.model import PromptLayer, PromptProfile

__all__ = [
    "COMPACT_SYSTEM_PROMPT",
    "COMPACT_TASK_MESSAGE",
    "SUMMARY_HEADER",
    "AdaptiveHistoryBuilder",
]


# Anthropic's request-body cap is 32MB and base64 inflates raw bytes by 4/3, so
# 12MiB of retained raw image payload (~16MiB encoded) leaves headroom for the
# current turn's attachments, prompt text, and tool schemas. Token counting
# cannot guard this dimension: capped context-cost estimates stay tiny while the
# wire payload grows, so without a byte budget a few large images would wedge
# the run on request-too-large errors with no compaction trigger in sight.
HISTORICAL_IMAGE_BYTE_BUDGET = 12 * 1024 * 1024


def _project_items(items, *, model_source: str = "", discard_unknown_reasoning: bool = False) -> list[LLMMessage]:
    # Historical image blocks are intentionally kept: rewriting a past user
    # message would mutate the prompt prefix and break provider prompt caching.
    # Images leave context when compaction flattens them to artifact refs, or
    # oldest-first when the cumulative payload exceeds the byte budget.
    projected: list[LLMMessage] = []
    real_user_flags: list[bool] = []
    for item in items:
        if item.kind == HistoryItemKind.MESSAGE:
            message = compatible_history_message(
                item.content,
                recorded_source=item.metadata.model_source,
                current_source=model_source,
                discard_unknown=discard_unknown_reasoning,
            )
            # Reminders are user-role but never start a turn: treating one as
            # a real user message would expire the current-turn exemption for
            # images the LLM has not seen yet.
            is_real_user = message.role == "user" and not item.metadata.runtime_reminder
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            message = tool_observation_to_llm_message(item.content)
            is_real_user = False
        else:
            continue
        if _is_legal_llm_message(message):
            projected.append(message)
            real_user_flags.append(is_real_user)
    return _apply_image_byte_budget(projected, real_user_flags)


def _apply_image_byte_budget(messages: list[LLMMessage], real_user_flags: list[bool]) -> list[LLMMessage]:
    sizes = [_message_image_bytes(message) for message in messages]
    image_indexes = [index for index, size in enumerate(sizes) if size > 0]
    if not image_indexes:
        return messages
    # The newest image-bearing message is exempt only while its turn is still
    # in flight (no real user message follows it — assistant/tool/reminder
    # messages from the same turn's loop don't end it): the current turn's
    # images must reach the LLM even when they alone exceed the budget, and
    # keeping the exemption across the whole turn keeps the prefix stable for
    # the tool loop. The next real user turn — even a text-only one — expires
    # the exemption, so an over-budget image message cannot pin the payload
    # above provider request-body caps forever: a run that hit
    # request-too-large self-heals on the next user turn. Exempt bytes still
    # count, so older images are evicted first to make room. Tool results can
    # also bear images, so several image messages may arrive within one turn:
    # the exemption then TRANSFERS to the newest one mid-turn, and an older
    # same-turn image whose newest-first cumulative load exceeds the budget is
    # stripped — possibly before the model ever saw it (its text remnant
    # survives). That is accepted: exempting the whole turn would let a loop
    # of large reads pin the payload far past provider caps with no self-heal
    # until the next user turn. Flip-once still holds — a message's load
    # (its own image bytes plus all newer messages') only grows as history
    # appends, and exemption loss (a newer image message, or a real user
    # message) is monotone too, so kept→stripped happens at most once per
    # message and the prefix mutation stays bounded. Worst-case retained
    # payload is budget + one exempt image, under Anthropic's 32MB body cap.
    newest = image_indexes[-1]
    turn_in_flight = not any(real_user_flags[newest + 1 :])
    exempt_index = newest if turn_in_flight else None
    used = 0
    projected = list(messages)
    changed = False
    for index in reversed(image_indexes):
        used += sizes[index]
        if index != exempt_index and used > HISTORICAL_IMAGE_BYTE_BUDGET:
            projected[index] = _strip_image_blocks(messages[index])
            changed = True
    return projected if changed else messages


def _message_blocks(message: LLMMessage) -> list[ContentBlock]:
    if message.role == "tool" and message.tool_result is not None:
        return message.tool_result.content
    return message.content


def _message_image_bytes(message: LLMMessage) -> int:
    return sum(_image_block_raw_bytes(block) for block in _message_blocks(message) if isinstance(block, ImageBlock))


def _image_block_raw_bytes(block: ImageBlock) -> int:
    if block.source == "base64":
        return len(block.data) * 3 // 4
    value = block.metadata.get("size_bytes")
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    # Artifact images always materialize to base64 at send time, so an
    # unrecorded size assumes the ingestion cap. url/file blocks ship as
    # references, not payload.
    return MAX_IMAGE_ATTACHMENT_BYTES if block.source == "artifact" else 0


def _strip_image_blocks(message: LLMMessage) -> LLMMessage:
    blocks = _message_blocks(message)
    kept: list[ContentBlock] = [block for block in blocks if not isinstance(block, ImageBlock)]
    images = [block for block in blocks if isinstance(block, ImageBlock)]
    # Caller invariant: only image-bearing messages reach a strip
    # (_apply_image_byte_budget filters on _message_image_bytes > 0), so the
    # marker always names at least one ref.
    assert images
    refs = ", ".join(image_block_ref(block) for block in images)
    marker = f"[image dropped from context: {refs}]"
    # The marker rides EVERY strip, not just image-only messages: the
    # surviving text (a read_file result line, an Attachments summary) still
    # claims an image was delivered, and without the correction the model
    # would believe it saw pixels that were stripped — possibly before they
    # ever reached it (mid-turn exemption transfer).
    kept = merge_marker_into_blocks(kept, marker)
    if message.role == "tool" and message.tool_result is not None:
        # The projection mirrors tool_result.content onto message.content;
        # strip both or the dropped image would still materialize (and count)
        # through the mirror list.
        return replace(message, content=kept, tool_result=replace(message.tool_result, content=kept))
    return replace(message, content=kept)


def _is_legal_llm_message(message: LLMMessage) -> bool:
    if message.role != "assistant":
        return True
    return bool(message.content) or bool(message.tool_calls)


TRANSCRIPT_OPEN = "<transcript>"
TRANSCRIPT_CLOSE = "</transcript>"


def _fence_transcript(text: str) -> str:
    """Wrap the flat transcript in explicit data delimiters.

    A bare transcript reads like a live conversation, and its tail can derail
    the compactor: an unanswered question or imperative text near the end
    pulls the model into continuing the dialog instead of compressing it (a
    transcript-embedded instruction wins the role contest). The fence marks
    the whole block as data; the compact prompts tell the model that nothing
    inside it is addressed to it. A literal closing tag inside the
    conversation content is defused so it cannot end the fence early.
    """
    body = text.replace(TRANSCRIPT_CLOSE, "[/transcript]")
    return f"{TRANSCRIPT_OPEN}\n{body}\n{TRANSCRIPT_CLOSE}"


def _flatten_items(items) -> str:
    """Convert history items into a flat text transcript for compaction."""
    lines: list[str] = []
    for item in items:
        if item.kind == HistoryItemKind.MESSAGE:
            if item.metadata.runtime_reminder:
                # Reminders reflect runtime state at injection time; keep the
                # stale operational noise out of compaction summaries.
                continue
            msg = item.content
            role = msg.role
            content = llm_message_text(msg, include_non_text_refs=True)
            if msg.tool_calls:
                if content:
                    lines.append(f"[{role}] {content}")
                for call in msg.tool_calls:
                    args = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)
                    lines.append(f"[{role} -> {call.name}] {args}")
            elif content:
                lines.append(f"[{role}] {content}")
        elif item.kind == HistoryItemKind.TOOL_RESULT:
            msg = tool_observation_to_llm_message(item.content)
            status = msg.metadata.get("status", "")
            tool_name = msg.metadata.get("tool_name", "")
            lines.append(f"[tool {tool_name}: {status}] {llm_message_text(msg)}")
        elif item.kind == HistoryItemKind.SUMMARY:
            lines.append(f"[summary] {str(item.content)}")
        elif item.kind == HistoryItemKind.ARTIFACT:
            lines.append(f"[artifact] {item.content.summary()}")
    return "\n".join(lines)


class AdaptiveHistoryBuilder(ContextBuilder):
    def __init__(
        self,
        token_budget: int,
        # 上下文窗口 token 上限。设为 0 则跳过 token 计数和 compact 触发。
        system_prompt: str = "",
        # 注入的 system 消息，如 ROLE_PROMPT。空字符串则不注入 system 消息。
        task_message: str = "",
        # 紧跟 system prompt 之后注入的 user 消息，用于显式任务指令（如 compact 节点）。
        tools: list[LLMToolSchema] | None = None,
        # Provider-neutral tool schemas are injected into ContextWindow.llm_tools.
        token_counter: TokenCounter | None = None,
        # Token 计数器，None 时不计数（estimated_tokens 为 0，不会触发 auto-compact）。
        compact_threshold: float = 0.9,
        # 触发 compact 的阈值比例（默认与 app 层 DEFAULT_COMPACT_THRESHOLD 一致）。
        # estimated_tokens 使用 context 成本计数：图片按封顶估算
        # （min(IMAGE_CONTEXT_TOKEN_CAP, payload 推算)）计入，而非 base64 体积；
        # 当 estimated_tokens > token_budget * compact_threshold 时，TruncationReport.overflow_tokens
        # > 0，route 函数据此路由到 compact 节点。
        prompt_profile: PromptProfile | None = None,
        # 分层 prompt profile。传入时优先使用 profile 渲染 prompt 层；
        # 未传入时保留 system_prompt/task_message 兼容路径。
        instruction_layers: tuple[PromptLayer, ...] = (),
        # 运行期解析出的 environment/project/user instruction layers。
        anchor_provider: Callable[[], CalibrationAnchor | None] | None = None,
        # usage 锚定校准的锚点来源,在 build() 时刻调用(与 runtime state
        # 的谓词同源:闭包持运行时、调用时取 run 执行态,resume/clear 换 run 后
        # 语义不变)。None = 无校准,纯本地估算。
        model_source: str = "",
        discard_unknown_reasoning: bool = False,
    ):
        self.token_budget = token_budget
        self.system_prompt = system_prompt
        self.task_message = task_message
        self.tools = tools
        self.llm_tools = tools
        self.token_counter = token_counter
        self.compact_threshold = compact_threshold
        self.prompt_profile = prompt_profile
        self.instruction_layers = instruction_layers
        self.anchor_provider = anchor_provider
        self.model_source = model_source
        self.discard_unknown_reasoning = discard_unknown_reasoning

    async def build(
        self,
        history: HistoryStore,
        *,
        node_id: str,
        run_id: str | None = None,
    ) -> ContextWindow:
        messages = self._prompt_messages()

        latest = history.latest_summary()
        if latest and isinstance(latest.content, str):
            messages.append(LLMMessage(role="user", content=[TextBlock(SUMMARY_HEADER + latest.content)]))
            relevant_items = history.items_after(latest.id)
        else:
            relevant_items = history.items()

        # 已落地的 EVICTION 标记先生效:llm 投影与 compact flat transcript
        # 共用同一淘汰后视图。
        items = apply_evictions(list(relevant_items))

        if self._uses_flat_transcript():
            # Compact mode: dump history as flat text so the LLM reads it as data, not dialog
            text = _flatten_items(items)
            if text:
                messages.append(LLMMessage(role="user", content=[TextBlock(_fence_transcript(text))]))
        else:
            messages.extend(
                _project_items(
                    items, model_source=self.model_source, discard_unknown_reasoning=self.discard_unknown_reasoning
                )
            )

        tokens = self._count(messages, self.llm_tools)
        ratio = self._calibration_ratio()
        truncated = 0
        suggestion: EvictionRecord | None = None
        final_tokens = tokens
        if self.token_budget > 0:
            # 有锚点时把触发线换算到本地口径(≡ 用 calibrated 与
            # budget×threshold 比较),淘汰试算与水位保持本地对本地。
            budget_at = int(self.token_budget * self.compact_threshold / (ratio if ratio is not None else 1.0))
            if tokens > budget_at:
                # 第一级:先试算工具结果淘汰(零 LLM 成本)。overflow 按试算
                # 淘汰后的总数计——淘汰足够则 gate 直接放行给 llm,不够才落
                # 到全量 LLM 压缩。flat transcript 模式(compact 节点)只
                # 应用已有标记,不再试算。
                if not self._uses_flat_transcript():
                    suggestion = self._propose_eviction(items, tokens, budget_at, ratio)
                if suggestion is not None:
                    final_tokens = tokens - suggestion.tokens_saved
                truncated = max(final_tokens - budget_at, 0)

        return ContextWindow(
            llm_messages=messages,
            llm_tools=self.llm_tools,
            # estimated_tokens 恒为本地计数:它落到 step 后是下一次 ratio 的
            # 分母,写校准值会自反馈复利。
            estimated_tokens=tokens,
            estimator_version=getattr(self.token_counter, "estimator_version", 0),
            model_source=self.model_source,
            calibrated_tokens=round(tokens * ratio) if ratio is not None else None,
            truncation_report=TruncationReport(
                original_tokens=tokens,
                final_tokens=final_tokens,
                overflow_tokens=truncated,
                strategy="adaptive",
                calibration_ratio=ratio,
                eviction_suggestion=suggestion,
            ),
        )

    def _calibration_ratio(self) -> float | None:
        if self.anchor_provider is None:
            return None
        # 锚点分母经选步过滤为 TOKEN_ESTIMATOR_VERSION 口径;当前 counter 未声明
        # 同一口径(自定义实现/None 按 0)时不套用校准比,避免跨口径乘比。
        if getattr(self.token_counter, "estimator_version", 0) != TOKEN_ESTIMATOR_VERSION:
            return None
        anchor = self.anchor_provider()
        if anchor is None:
            return None
        return anchor.ratio()

    def _propose_eviction(
        self,
        items: list[HistoryItem],
        tokens: int,
        budget_at: int,
        ratio: float | None = None,
    ) -> EvictionRecord | None:
        if self.token_counter is None:
            return None
        # 淘汰到滞后水位而非 trigger 本身,避免"刚淘汰又撞线"的每 turn
        # 前缀突变;豁免投影尾部最近 EVICTION_EXEMPT_TAIL_RATIO × budget
        # token 的条目(模型正在依赖的近期工作集,不看 turn 边界)。
        # budget_at 已按校准 ratio 换算到本地口径,水位随之自动缩放;豁免
        # 窗的语义是"真实容量 25% 的近期工作集",同样换算。
        return propose_eviction(
            items,
            saving_for=self._eviction_saving,
            current_tokens=tokens,
            target_tokens=int(budget_at * EVICTION_WATERMARK_RATIO),
            exempt_from_index=exempt_tail_boundary(
                items,
                size_for=self._item_projected_size,
                exempt_budget=int(
                    self.token_budget * EVICTION_EXEMPT_TAIL_RATIO / (ratio if ratio is not None else 1.0)
                ),
            ),
            reason="auto",
        )

    def _eviction_saving(self, item: HistoryItem) -> int:
        return stub_token_saving(item, self._count)

    def _item_projected_size(self, item: HistoryItem) -> int:
        if item.kind == HistoryItemKind.MESSAGE:
            message = compatible_history_message(
                item.content,
                recorded_source=item.metadata.model_source,
                current_source=self.model_source,
                discard_unknown=self.discard_unknown_reasoning,
            )
            return self._count([message])
        if item.kind == HistoryItemKind.TOOL_RESULT:
            return self._count([tool_observation_to_llm_message(item.content)])
        return 0

    def _count(self, messages: list[LLMMessage], tools: list[LLMToolSchema] | None = None) -> int:
        if self.token_counter is None:
            return 0
        return self.token_counter.count(messages, tools, include_image_payload=False)

    def _prompt_messages(self) -> list[LLMMessage]:
        if self.prompt_profile is not None:
            return PromptAssembler(self.prompt_profile).render_profile_messages(extra_layers=self.instruction_layers)

        messages: list[LLMMessage] = []
        if self.system_prompt:
            messages.append(LLMMessage(role="system", content=[TextBlock(self.system_prompt)]))
        if self.instruction_layers:
            messages.extend(
                PromptAssembler(PromptProfile(name="instructions")).render_profile_messages(
                    extra_layers=self.instruction_layers
                )
            )
        if self.task_message:
            messages.append(LLMMessage(role="user", content=[TextBlock(self.task_message)]))
        return messages

    def _uses_flat_transcript(self) -> bool:
        if self.task_message:
            return True
        return self.prompt_profile is not None and self.prompt_profile.name == "compact"

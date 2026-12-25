from __future__ import annotations

import json
import math
from typing import Any, Protocol

from austere.core.llm.attachment_limits import MAX_IMAGE_ATTACHMENT_BYTES
from austere.core.llm.messages import ImageBlock, LLMMessage, LLMToolSchema, TextBlock
from austere.core.llm.reasoning_details import reasoning_countable_texts

# Providers downscale oversized images before tokenizing, so one image costs at
# most ~1.6k context tokens (Anthropic caps near 1600) regardless of file size.
# The context-cost estimate (include_image_payload=False) is capped here; the
# uncapped payload estimate stays for media/wire-size concerns.
IMAGE_CONTEXT_TOKEN_CAP = 1600

# 估算口径版本:TiktokenCounter 的计数语义变化时必须递增。窗口带着它持久化,
# usage 校准锚点只认同版本的 step——否则旧口径的 estimated_tokens 会作为分母
# 污染 ratio(如 issue 018 前的 reasoning JSON 口径,分母虚高 →resume 后首调
# 用 calibrated 大幅低估)。旧快照无此键,按 0 处理,永不成锚。
# v2 counts special-token spellings as ordinary data, including tool results.
TOKEN_ESTIMATOR_VERSION = 2


class TokenCounter(Protocol):
    # 实现声明自己的计数口径版本(TiktokenCounter 用 TOKEN_ESTIMATOR_VERSION,
    # 语义变化时递增)。未声明按 0 处理:产出的估算不作校准锚点分母,builder
    # 也不对其套用校准比——口径未知就不跨口径乘比。
    estimator_version: int

    def count(
        self,
        messages: list[LLMMessage],
        tools: list[Any] | None = None,
        *,
        include_image_payload: bool = True,
    ) -> int: ...


class TiktokenCounter:
    estimator_version = TOKEN_ESTIMATOR_VERSION

    def __init__(self, model: str = "cl100k_base"):
        import tiktoken

        try:
            self._encoder = tiktoken.get_encoding(model)
        except OSError:
            raise RuntimeError(
                "Cannot load the tokenizer. Check network access to openaipublic.blob.core.windows.net "
                "and write access to the tiktoken cache, then restart."
            ) from None
        # 逐段文本的计数缓存,按代替换:每次 count() 只保留本次窗口用到的文本,
        # 上一代仅供查找。窗口在每次 build 都会全量重算,而绝大多数历史文本不变;
        # 缓存不改变计数结果,所以不涉及 TOKEN_ESTIMATOR_VERSION。
        self._counts: dict[str, int] = {}
        self._generation: dict[str, int] = {}

    def count(
        self,
        messages: list[LLMMessage],
        tools: list[Any] | None = None,
        *,
        include_image_payload: bool = True,
    ) -> int:
        self._generation = {}
        total = 0
        for message in messages:
            if not isinstance(message, LLMMessage):
                raise TypeError(
                    "TiktokenCounter.count() expects LLMMessage instances; dict messages are no longer accepted"
                )
            total += self._count_llm_message(message, include_image_payload=include_image_payload)
        if tools:
            total += self._count_tools(tools)
        self._counts = self._generation
        return total

    def _encoded_len(self, text: str) -> int:
        tokens = self._generation.get(text)
        if tokens is None:
            tokens = self._counts.get(text)
            if tokens is None:
                tokens = len(self._encoder.encode_ordinary(text))
            self._generation[text] = tokens
        return tokens

    def _count_llm_message(self, message: LLMMessage, *, include_image_payload: bool) -> int:
        if message.role == "tool" and message.tool_result is not None:
            total = self._count_blocks(message.tool_result.content, include_image_payload=include_image_payload)
        else:
            total = self._count_blocks(message.content, include_image_payload=include_image_payload)
        if message.reasoning is not None:
            # 按 wire 语义每段可读 reasoning 文本恰计一次;协议 blob(签名/加密
            # 内容/raw item JSON)不按文本计,否则会数倍高估 provider 实际输入。
            for reasoning_text in reasoning_countable_texts(message.reasoning):
                total += self._encoded_len(reasoning_text)
        for call in message.tool_calls:
            total += self._encoded_len(call.name)
            total += self._encoded_len(json.dumps(call.arguments, ensure_ascii=False, sort_keys=True))
        return total

    def _count_blocks(self, blocks: list[Any], *, include_image_payload: bool) -> int:
        total = 0
        for block in blocks:
            if isinstance(block, TextBlock):
                total += self._encoded_len(block.text)
            elif isinstance(block, ImageBlock):
                total += self._count_image_block(block, include_image_payload=include_image_payload)
        return total

    def _count_image_block(self, block: ImageBlock, *, include_image_payload: bool) -> int:
        metadata = " ".join(part for part in (block.mime_type, block.artifact_id) if part)
        if not include_image_payload:
            ref = block.artifact_id or block.uri
            payload = self._image_payload_estimate(block)
            context_cost = IMAGE_CONTEXT_TOKEN_CAP if payload is None else min(IMAGE_CONTEXT_TOKEN_CAP, payload)
            return context_cost + self._encoded_len(" ".join(part for part in (metadata, ref) if part))
        payload = self._image_payload_estimate(block)
        if payload is not None:
            return payload + self._encoded_len(metadata)
        ref = block.artifact_id or block.uri
        return 85 + self._encoded_len(ref)

    def _image_payload_estimate(self, block: ImageBlock) -> int | None:
        if block.source == "base64":
            return max(256, len(block.data) // 4)
        if block.source == "artifact":
            size = _image_size_bytes(block)
            base64_chars = math.ceil(size * 4 / 3)
            return max(256, base64_chars // 4)
        return None

    def _count_tools(self, tools: list[Any]) -> int:
        serializable = []
        for tool in tools:
            if isinstance(tool, LLMToolSchema):
                serializable.append(
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "input_schema": tool.input_schema,
                    }
                )
            else:
                serializable.append(tool)
        serialized_tools = json.dumps(serializable, ensure_ascii=False, sort_keys=True)
        return self._encoded_len(serialized_tools)


def _image_size_bytes(block: ImageBlock) -> int:
    value = block.metadata.get("size_bytes")
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return MAX_IMAGE_ATTACHMENT_BYTES

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from austere.core.llm.messages import ReasoningContent


def reasoning_countable_texts(reasoning: ReasoningContent) -> list[str]:
    """提取 reasoning 中模型可见、实际会上 wire 的文本,供 token 估算按文本计数。

    规则镜像各 adapter 序列化器实际发送的份数:

    - wire_format 为 openai_responses 且 details 含 raw item
      (``type == "reasoning"``)时只取这些 item 的嵌套 summary/content 文本——
      流式 ``*.done`` 文本碎片与 raw item 重复且不上 wire,跳过。一个 raw item
      都没有(provider 未回 reasoning output item)时是本函数唯一**故意**偏离
      「镜像 wire 份数」的地方:碎片同样不上 wire,却仍按文本计——模型确实产出
      过这段推理,宁可保守高估也不计 0。未标注
      wire_format 的 reasoning 不走此分支:adapter 产出的消息必带标注且标注随
      快照往返,未标注只可能来自非 adapter 构造;各序列化器都接受 None,按其中
      会双发的 chat 口径保守计数(通用路径 + 双发镜像);
    - 否则提取每个 detail 的可读文本字段(``thinking`` / ``text`` / str 型
      ``summary``);
    - chat_completions 序列化器对不要求结构化回放的 details 会把
      ``reasoning.text`` 与 details **同时**上 wire(两份都计费),该情形两份
      都计;其余 wire 上二者互斥,details 有文本则忽略 ``reasoning.text``;
    - details 无可读文本时回退 ``reasoning.text``。

    ``signature`` / ``encrypted_content`` / ``data`` 等协议 blob 永不按文本计:
    provider 不会把这份本地 JSON 当普通文本 tokenize。opaque-only item 当前计
    0——估算因此偏低,若要按 provider 回放计费补偿,应在此处按真实 run 标定
    per-item 常数。
    """
    wire_format = reasoning.metadata.get("wire_format")
    details = reasoning.details or []
    dict_details = [detail for detail in details if isinstance(detail, dict)]
    if wire_format == "openai_responses":
        raw_response_items = [detail for detail in dict_details if detail.get("type") == "reasoning"]
        if raw_response_items:
            return [text for item in raw_response_items for text in _nested_reasoning_part_texts(item)]
    texts: list[str] = []
    for detail in dict_details:
        for key in ("thinking", "text", "summary"):
            value = detail.get(key)
            if isinstance(value, str) and value:
                texts.append(value)
        texts.extend(_nested_reasoning_part_texts(detail))
    if not texts:
        return [reasoning.text] if reasoning.text else []
    if (
        reasoning.text
        and wire_format in {None, "chat_completions"}
        and not requires_structured_reasoning_replay(normalize_chat_reasoning_details(details))
    ):
        return [reasoning.text, *texts]
    return texts


def _nested_reasoning_part_texts(item: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("summary", "content"):
        parts = item.get(key)
        if not isinstance(parts, list):
            continue
        for part in parts:
            if isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str) and text:
                    texts.append(text)
    return texts


def normalize_chat_reasoning_details(details: list[Any] | None) -> list[Any]:
    if not details:
        return []

    blocks: dict[tuple[Any, ...], dict[str, Any]] = {}
    output_order: list[tuple[str, Any]] = []
    for detail in details:
        if not isinstance(detail, dict):
            output_order.append(("detail", detail))
            continue
        key = _reasoning_detail_key(detail)
        if key is None:
            output_order.append(("detail", dict(detail)))
            continue
        if key not in blocks:
            blocks[key] = {}
            output_order.append(("block", key))
        blocks[key] = _merge_reasoning_detail(blocks[key], detail)

    normalized: list[Any] = []
    for kind, value in output_order:
        if kind == "detail":
            normalized.append(value)
            continue
        block = blocks.get(value)
        if block and not _is_signature_only_reasoning_detail(block):
            normalized.append(dict(block))
    return normalized


def requires_structured_reasoning_replay(details: list[Any]) -> bool:
    for detail in details:
        if not isinstance(detail, dict):
            continue
        if detail.get("signature"):
            return True
        if detail.get("format") in {
            "anthropic-claude-v1",
            "openai-responses-v1",
            "azure-openai-responses-v1",
            "xai-responses-v1",
        }:
            return True
        if detail.get("encrypted_content") or detail.get("data"):
            return True
    return False


def _reasoning_detail_key(detail: dict[str, Any]) -> tuple[Any, ...] | None:
    detail_id = detail.get("id")
    if detail_id:
        return ("id", str(detail_id))
    detail_type = detail.get("type")
    index = detail.get("index")
    if detail_type is not None and index is not None:
        return ("indexed", str(detail.get("format") or ""), str(detail_type), index)
    return None


def _merge_reasoning_detail(existing: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    is_text_detail = _is_streamed_reasoning_text_detail(detail)
    for key, value in detail.items():
        if key == "text" and is_text_detail:
            if value:
                merged["text"] = str(merged.get("text") or "") + str(value)
            elif "text" not in merged:
                merged["text"] = str(value or "")
            continue
        if key not in merged or _is_empty_reasoning_detail_value(merged[key]):
            merged[key] = value
        elif merged[key] == value:
            continue
        elif key == "signature" and value:
            merged[key] = value
    return merged


def _is_streamed_reasoning_text_detail(detail: dict[str, Any]) -> bool:
    detail_type = str(detail.get("type") or "")
    return detail_type in {"reasoning.text", "text"} or detail_type.endswith(".text")


def _is_empty_reasoning_detail_value(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _is_signature_only_reasoning_detail(detail: dict[str, Any]) -> bool:
    return bool(detail.get("signature")) and not detail.get("text") and _is_streamed_reasoning_text_detail(detail)

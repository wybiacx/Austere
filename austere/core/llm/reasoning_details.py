from __future__ import annotations

from typing import Any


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

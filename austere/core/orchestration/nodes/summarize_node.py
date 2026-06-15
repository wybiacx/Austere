from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET

from austere.core.llm import ModelRouter
from austere.core.llm.messages import LLMMessage, TextBlock, serialize_llm_message_to_openai_chat
from austere.core.orchestration.node import NodeContext, NodeResult
from austere.core.runtime.event import EventKind
from austere.core.runtime.step import Usage

_LOG = logging.getLogger(__name__)


class SummarizeNode:
    def __init__(self, id: str, model_router: ModelRouter, *, purpose: str = "compact"):
        self.id = id
        self.model_router = model_router
        self.purpose = purpose

    async def run(self, ctx: NodeContext) -> NodeResult:
        content = ""
        usage: dict | None = None
        llm = await self.model_router.acquire(self.id, self.purpose)

        async for chunk in llm.generate_stream(ctx.window.llm_messages, None):
            if chunk.delta_type == "text":
                content += chunk.text
            elif chunk.delta_type == "reasoning":
                metadata = {"provider_field": chunk.reasoning_field} if chunk.reasoning_field else {}
                ctx.emit(EventKind.THINKING_DELTA, {"text": chunk.text, "metadata": metadata})
            elif chunk.delta_type == "done":
                usage = chunk.usage

        summary = normalize_summary_content(content)
        message = LLMMessage(role="assistant", content=[TextBlock(summary)] if summary else [])
        return NodeResult(
            llm_messages=[message],
            messages=[serialize_llm_message_to_openai_chat(message)],
            usage=Usage.from_dict(usage or {}),
            output_text=summary,
            summary=summary,
        )


def normalize_summary_content(content: str) -> str:
    summary = _strip_code_fence(content.strip())
    if not summary.lower().startswith("<summary"):
        return summary
    try:
        root = ET.fromstring(summary)
    except ET.ParseError:
        return _strip_outer_summary_tag(summary)
    if root.tag != "summary":
        return summary
    return _summary_xml_to_markdown(root).strip()


def _strip_code_fence(text: str) -> str:
    match = re.fullmatch(r"```(?:[A-Za-z0-9_-]+)?\s*\n(?P<body>.*)\n```", text, flags=re.DOTALL)
    return match.group("body").strip() if match else text


def _strip_outer_summary_tag(text: str) -> str:
    text = re.sub(r"(?is)^<summary(?:\s[^>]*)?>", "", text.strip(), count=1)
    text = re.sub(r"(?is)</summary>$", "", text.strip(), count=1)
    return text.strip()


def _summary_xml_to_markdown(root: ET.Element) -> str:
    sections: list[str] = []
    simple_labels = {
        "user_intent": "User intent",
        "current_state": "Current state",
        "decisions": "Decisions",
        "open_questions": "Open questions",
    }
    for tag, label in simple_labels.items():
        text = _element_text(root.find(tag))
        if text:
            sections.append(f"{label}: {text}")

    actions = root.find("actions")
    action_lines: list[str] = []
    if actions is not None:
        for action in actions.findall("action"):
            tool = _element_text(action.find("tool")) or "action"
            purpose = _element_text(action.find("purpose"))
            result = _element_text(action.find("result"))
            details = "; ".join(part for part in (purpose, result) if part)
            action_lines.append(f"- {tool}: {details}" if details else f"- {tool}")
        actions_text = _element_text(actions)
        if not action_lines and actions_text:
            action_lines.append(f"- {actions_text}")
    if action_lines:
        insert_at = 1 if sections and sections[0].startswith("User intent:") else len(sections)
        sections.insert(insert_at, "Actions:\n" + "\n".join(action_lines))

    expected_tags = {*simple_labels, "actions"}
    unknown_lines: list[str] = []
    for child in root:
        if child.tag in expected_tags:
            continue
        text = _element_text(child)
        if text:
            unknown_lines.append(f"- {child.tag}: {text}")
    if unknown_lines:
        unknown_tags = ", ".join(child.tag for child in root if child.tag not in expected_tags)
        _LOG.warning("Unexpected summary XML tag(s): %s", unknown_tags)
        sections.append("Additional summary:\n" + "\n".join(unknown_lines))

    if sections:
        return "\n\n".join(sections)
    return _element_text(root)


def _element_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return " ".join(" ".join(element.itertext()).split())

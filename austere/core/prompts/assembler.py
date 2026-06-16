from __future__ import annotations

from austere.core.llm.messages import LLMMessage, TextBlock
from austere.core.prompts.model import PromptLayer, PromptProfile


class PromptAssembler:
    def __init__(self, profile: PromptProfile):
        self.profile = profile

    def ordered_layers(self, *, extra_layers: tuple[PromptLayer, ...] = ()) -> list[PromptLayer]:
        return [
            layer
            for _index, layer in sorted(
                enumerate((*self.profile.layers, *extra_layers)),
                key=lambda item: (item[1].priority, item[0]),
            )
        ]

    def render_profile_messages(
        self,
        *,
        extra_layers: tuple[PromptLayer, ...] = (),
        merge_adjacent_roles: bool = True,
    ) -> list[LLMMessage]:
        messages = [layer.to_message() for layer in self.ordered_layers(extra_layers=extra_layers) if layer.content]
        if not merge_adjacent_roles:
            return messages
        return _merge_adjacent_role_messages(messages)

    def render_messages(
        self,
        *,
        extra_layers: tuple[PromptLayer, ...] = (),
        prefix_messages: list[LLMMessage] | None = None,
        suffix_messages: list[LLMMessage] | None = None,
    ) -> list[LLMMessage]:
        messages: list[LLMMessage] = []
        if prefix_messages:
            messages.extend(prefix_messages)
        messages.extend(self.render_profile_messages(extra_layers=extra_layers))
        if suffix_messages:
            messages.extend(suffix_messages)
        return messages


def _merge_adjacent_role_messages(messages: list[LLMMessage]) -> list[LLMMessage]:
    merged: list[LLMMessage] = []
    for message in messages:
        text = _single_text(message)
        if text is None:
            merged.append(message)
            continue
        previous_text = _single_text(merged[-1]) if merged and merged[-1].role == message.role else None
        if previous_text is not None:
            merged[-1] = LLMMessage(role=message.role, content=[TextBlock(f"{previous_text}\n\n{text}")])
        else:
            merged.append(message)
    return merged


def _single_text(message: LLMMessage) -> str | None:
    if len(message.content) != 1 or not isinstance(message.content[0], TextBlock):
        return None
    return message.content[0].text

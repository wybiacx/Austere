from __future__ import annotations

from typing import Any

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
    ) -> list[dict[str, Any]]:
        messages = [layer.to_message() for layer in self.ordered_layers(extra_layers=extra_layers) if layer.content]
        if not merge_adjacent_roles:
            return messages
        return _merge_adjacent_role_messages(messages)

    def render_messages(
        self,
        *,
        extra_layers: tuple[PromptLayer, ...] = (),
        prefix_messages: list[dict[str, Any]] | None = None,
        suffix_messages: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        if prefix_messages:
            messages.extend(prefix_messages)
        messages.extend(self.render_profile_messages(extra_layers=extra_layers))
        if suffix_messages:
            messages.extend(suffix_messages)
        return messages


def _merge_adjacent_role_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if not isinstance(content, str):
            merged.append(message)
            continue
        if merged and merged[-1].get("role") == role and isinstance(merged[-1].get("content"), str):
            merged[-1] = {
                **merged[-1],
                "content": f"{merged[-1]['content']}\n\n{content}",
            }
        else:
            merged.append(message)
    return merged

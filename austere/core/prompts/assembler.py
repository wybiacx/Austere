from __future__ import annotations

from typing import Any

from austere.core.prompts.model import PromptLayer, PromptProfile


class PromptAssembler:
    def __init__(self, profile: PromptProfile):
        self.profile = profile

    def ordered_layers(self) -> list[PromptLayer]:
        return [
            layer
            for _index, layer in sorted(
                enumerate(self.profile.layers),
                key=lambda item: (item[1].priority, item[0]),
            )
        ]

    def render_profile_messages(self) -> list[dict[str, Any]]:
        return [layer.to_message() for layer in self.ordered_layers() if layer.content]

    def render_messages(
        self,
        *,
        prefix_messages: list[dict[str, Any]] | None = None,
        suffix_messages: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        if prefix_messages:
            messages.extend(prefix_messages)
        messages.extend(self.render_profile_messages())
        if suffix_messages:
            messages.extend(suffix_messages)
        return messages

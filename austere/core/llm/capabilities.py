from __future__ import annotations

from dataclasses import dataclass, fields, replace


@dataclass(frozen=True)
class ModelCapabilities:
    tool_calling: bool | None = None
    json_mode: bool | None = None
    structured_output: bool | None = None
    reasoning: bool | None = None
    vision: bool | None = None
    stream_usage: bool | None = None
    parallel_tool_calls: bool | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None

    def merge(self, other: ModelCapabilities | None) -> ModelCapabilities:
        """Return a copy with ``other``'s non-None fields overriding ``self``.

        Used so a user-provided partial capabilities object overrides only the
        fields it sets, while every unset (``None``) field inherits the base
        (per-provider) default. ``None`` means "inherit".
        """
        if other is None:
            return self
        overrides = {
            f.name: getattr(other, f.name)
            for f in fields(self)
            if getattr(other, f.name) is not None
        }
        return replace(self, **overrides)

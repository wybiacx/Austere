"""Built-in LLM provider presets exposed by the CLI/SDK."""

from __future__ import annotations

BUILTIN_PROVIDER_PRESETS = ("deepseek", "openrouter")
BUILTIN_PRESET_TYPES = {
    "deepseek": "chat_completions",
    "openrouter": "chat_completions",
}

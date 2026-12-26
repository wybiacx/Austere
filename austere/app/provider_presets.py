"""Built-in LLM provider presets exposed by the CLI/SDK."""

from __future__ import annotations

from typing import NamedTuple

BUILTIN_PROVIDER_PRESETS = ("deepseek", "openrouter")
BUILTIN_PRESET_TYPES = {
    "deepseek": "chat_completions",
    "openrouter": "chat_completions",
}


# Setup templates produce ordinary file providers. Adding a template must not
# implicitly enable a new built-in provider or change SDK fallback rules.
class SetupService(NamedTuple):
    name: str
    label: str
    protocol: str
    url: str = ""


CHAT = "chat_completions"
MESSAGES = "anthropic_messages"
RESPONSES = "openai_responses"

SETUP_SERVICES = (
    SetupService("deepseek", "DeepSeek", "deepseek", "https://api.deepseek.com/v1"),
    SetupService("openai", "OpenAI", RESPONSES, "https://api.openai.com/v1"),
    SetupService("anthropic", "Anthropic", MESSAGES, "https://api.anthropic.com"),
    SetupService("openrouter", "OpenRouter", "openrouter", "https://openrouter.ai/api/v1"),
    SetupService("gemini", "Gemini Developer API", CHAT, "https://generativelanguage.googleapis.com/v1beta/openai"),
    SetupService("ark", "Volcengine Ark (Beijing)", CHAT, "https://ark.cn-beijing.volces.com/api/v3"),
    SetupService("bailian", "Alibaba Cloud (Beijing)", CHAT, "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    SetupService(
        "bailian-intl", "Alibaba Cloud (Singapore)", CHAT, "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    ),
    SetupService("zhipu", "Zhipu AI (China)", CHAT, "https://open.bigmodel.cn/api/paas/v4"),
    SetupService("zai", "Z.AI (Global)", CHAT, "https://api.z.ai/api/paas/v4"),
    SetupService("minimax", "MiniMax (China)", MESSAGES, "https://api.minimax.cn/anthropic"),
    SetupService("minimax-intl", "MiniMax (Global)", MESSAGES, "https://api.minimax.io/anthropic"),
    SetupService("kimi", "Kimi (China)", CHAT, "https://api.moonshot.cn/v1"),
    SetupService("kimi-intl", "Kimi (Global)", CHAT, "https://api.moonshot.ai/v1"),
    SetupService("siliconflow", "SiliconFlow (China)", CHAT, "https://api.siliconflow.cn/v1"),
    SetupService("groq", "Groq", CHAT, "https://api.groq.com/openai/v1"),
    SetupService("mistral", "Mistral", CHAT, "https://api.mistral.ai/v1"),
    SetupService("custom", "Custom / OpenAI Chat Completions", CHAT),
    SetupService("custom-responses", "Custom / OpenAI Responses", RESPONSES),
    SetupService("custom-anthropic", "Custom / Anthropic Messages", MESSAGES),
)

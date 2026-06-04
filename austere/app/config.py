"""Runtime configuration for the interactive REPL."""

import os

from austere.core.prompts.catalog import ROLE_PROMPT

__all__ = ["DEFAULT_MODELS", "ROLE_PROMPT", "resolve_config", "resolve_model_name"]

DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
    "local": "Qwen3.6-27B",
}


def resolve_model_name(provider: str, model: str | None) -> str:
    provider = provider.lower()
    if provider not in DEFAULT_MODELS:
        raise ValueError(f"Unknown provider: {provider}")
    return model or DEFAULT_MODELS[provider]


def resolve_config(provider: str, model: str | None) -> dict:
    provider = provider.lower()
    model_name = resolve_model_name(provider, model)

    if provider == "deepseek":
        api_key = os.getenv("DEEPSEEK_API_KEY")
    elif provider == "openrouter":
        api_key = os.getenv("OPENROUTER_API_KEY")
    elif provider == "local":
        api_key = "not-needed"
    else:
        raise ValueError(f"Unknown provider: {provider}")

    if not api_key:
        raise RuntimeError(f"{provider.upper()}_API_KEY not found in environment")

    llm_config: dict = {
        "provider": provider,
        "model_name": model_name,
        "api_key": api_key,
        "temperature": 0.3,
    }
    if provider == "openrouter":
        llm_config["base_url"] = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        llm_config["extra_body"] = {"reasoning": {"enabled": True}}
    elif provider == "deepseek":
        llm_config["base_url"] = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    elif provider == "local":
        llm_config["base_url"] = os.getenv("LOCAL_BASE_URL", "http://127.0.0.1:8000/v1")

    return llm_config

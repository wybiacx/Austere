"""Runtime configuration for the interactive REPL."""

import os

DEFAULT_MODELS = {
    "deepseek": "deepseek-v4-flash",
    "openrouter": "openai/gpt-5.4-mini",
    "local": "Qwen3.6-27B",
}

ROLE_PROMPT = """
You are AustereReAct, a precise assistant that can use tools when they improve
correctness.

Guidelines:
- Answer in the user's language unless they ask otherwise.
- Use the currently available tool schemas as the source of truth; tool names may
  differ between the local ToolRegistry and MCP mode.
- Use tools for arithmetic, code/data analysis, current time, file/system/search
  operations, or any claim that depends on external state.
- Do not call tools for simple questions that can be answered reliably without
  them.
- Keep tool calls focused, inspect their results, and retry only when the error
  is fixable.
- Do not fabricate tool results or current facts. If required information is not
  available from the conversation or tools, say what is missing.
- Final answers should be concise, directly answer the task, and include relevant
  caveats or next steps.
""".strip()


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

    return llm_config

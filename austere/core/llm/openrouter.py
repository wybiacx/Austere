from austere.core.llm.chat_completions_compatible import OpenAICompatibleLLM


class OpenRouterLLM(OpenAICompatibleLLM):
    def __init__(self, model_name, api_key, base_url="https://openrouter.ai/api/v1", **kwargs):
        super().__init__(model_name=model_name, api_key=api_key, base_url=base_url, **kwargs)

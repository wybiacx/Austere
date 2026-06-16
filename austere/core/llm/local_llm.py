from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM


class LocalLLM(ChatCompletionsCompatibleLLM):
    def __init__(self, model_name, base_url, api_key="not-needed", **kwargs):
        super().__init__(model_name=model_name, api_key=api_key, base_url=base_url, **kwargs)

from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM


class DeepSeekLLM(ChatCompletionsCompatibleLLM):
    def __init__(self, model_name, api_key, base_url="https://api.deepseek.com/v1", **kwargs):
        super().__init__(model_name=model_name, api_key=api_key, base_url=base_url, **kwargs)

from austere.core.llm.openai_compatible import OpenAICompatibleLLM


class LocalLLM(OpenAICompatibleLLM):
    def __init__(self, model_name, api_key="not-needed", base_url="http://192.168.192.124:8000/v1", **kwargs):
        super().__init__(model_name=model_name, api_key=api_key, base_url=base_url, **kwargs)

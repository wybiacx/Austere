class LLMFactory:
    @staticmethod
    def create_llm(provider: str, model_name: str, api_key: str, **kwargs):
        # Adapters import their provider SDKs; load only the selected one.
        provider = provider.lower()
        # Built-in provider presets (selected by name, without a settings file).
        if provider == "deepseek":
            from austere.core.llm.deepseek import DeepSeekLLM

            return DeepSeekLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "openrouter":
            from austere.core.llm.openrouter import OpenRouterLLM

            return OpenRouterLLM(model_name=model_name, api_key=api_key, **kwargs)
        # Settings-file adapter kinds (API shapes).
        elif provider == "chat_completions":
            from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM

            return ChatCompletionsCompatibleLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "anthropic_messages":
            from austere.core.llm.anthropic_messages import AnthropicMessagesLLM

            return AnthropicMessagesLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "openai_responses":
            from austere.core.llm.openai_responses import OpenAIResponsesLLM

            return OpenAIResponsesLLM(model_name=model_name, api_key=api_key, **kwargs)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")


# 使用示例：
# pro_brain = LLMFactory.create_llm("deepseek", "deepseek-v4-pro", "your-api-key")
# flash_brain = LLMFactory.create_llm("deepseek", "deepseek-v4-flash", "your-api-key")

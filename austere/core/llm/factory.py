from austere.core.llm.anthropic_messages import AnthropicMessagesLLM
from austere.core.llm.chat_completions_compatible import ChatCompletionsCompatibleLLM
from austere.core.llm.deepseek import DeepSeekLLM
from austere.core.llm.local_llm import LocalLLM
from austere.core.llm.openai_responses import OpenAIResponsesLLM
from austere.core.llm.openrouter import OpenRouterLLM


class LLMFactory:
    @staticmethod
    def create_llm(provider: str, model_name: str, api_key: str, **kwargs):
        provider = provider.lower()
        # Built-in provider presets (CLI --provider / no-file path).
        if provider == "deepseek":
            return DeepSeekLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "openrouter":
            return OpenRouterLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "local":
            return LocalLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "anthropic":
            return AnthropicMessagesLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "openai":
            return OpenAIResponsesLLM(model_name=model_name, api_key=api_key, **kwargs)
        # setting.json adapter kinds (API shapes).
        elif provider == "chat_completions":
            return ChatCompletionsCompatibleLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "anthropic_messages":
            return AnthropicMessagesLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "openai_responses":
            return OpenAIResponsesLLM(model_name=model_name, api_key=api_key, **kwargs)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")


# 使用示例：
# pro_brain = LLMFactory.create_llm("deepseek", "deepseek-v4-pro", "your-api-key")
# flash_brain = LLMFactory.create_llm("deepseek", "deepseek-v4-flash", "your-api-key")

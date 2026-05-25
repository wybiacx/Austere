
from core_v2.llm.deepseek import DeepSeekLLM
from core_v2.llm.local_llm import LocalLLM
from core_v2.llm.openrouter import OpenRouterLLM



class LLMFactory:
    @staticmethod
    def create_llm(provider: str, model_name: str, api_key: str, **kwargs):
        provider = provider.lower()
        if provider == "deepseek":
            return DeepSeekLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "openrouter":
            return OpenRouterLLM(model_name=model_name, api_key=api_key, **kwargs)
        elif provider == "local":
            return LocalLLM(model_name=model_name, api_key=api_key, **kwargs)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")
        
        
# 使用示例：
# pro_brain = LLMFactory.create_llm("deepseek", "deepseek-v4-pro", "your-api-key")
# flash_brain = LLMFactory.create_llm("deepseek", "deepseek-v4-flash", "your-api-key")

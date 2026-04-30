
import openai
from core.llm.base import BaseLLM, LLMCallResult
from typing import List, Dict, Optional


class DeepSeekLLM(BaseLLM):
    
    def __init__(self, model_name, api_key, base_url = "https://api.deepseek.com/v1", **kwargs):
        super().__init__(model_name, api_key, base_url, **kwargs)
        self.client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url)
        
        
    async def generate(self, messages: List[Dict], tools: Optional[List[Dict]] = None, **kwargs) -> LLMCallResult:
        
        client_kwargs = {
            "model": self.model_name,
            "messages": messages,
            **kwargs,
        }
        
        if tools is not None:
            client_kwargs["tools"] = tools
            
        
        response = await self.client.chat.completions.create(**client_kwargs)
        
        msg = response.choices[0].message
        usage = response.usage.model_dump() if response.usage else {}
        
        return LLMCallResult(
            usage=usage,
            message_raw=msg.model_dump(),
        )
        

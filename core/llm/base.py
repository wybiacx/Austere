
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from dataclasses import dataclass



@dataclass
class LLMCallResult:
    usage: Dict[str, Any]
    message_raw: Dict


class BaseLLM(ABC):
    
    def __init__(self, model_name: str,api_key: str, base_url: str, **kwargs):
        self.model_name = model_name
        self.api_key = api_key
        self.base_url = base_url
        self.kwargs = kwargs
        
    @abstractmethod
    async def generate(self, messages: List[Dict], tools: Optional[List[Dict]] = None) -> LLMCallResult:
        
        pass
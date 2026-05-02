

from typing import Callable, List, Dict
import json


class ToolRegistry:
    
    def __init__(self):
        self.tools: Dict[str, Callable] = {}
        self.schemas: List[Dict] = []
        
    def register(
        self,
        name: str,
        description: str,
        parameters: dict,
        func: Callable,
    ):
        
        self.tools[name] = func
        self.schemas.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": parameters,
                },
            }
        )
        
    def execute(self, name: str, arguments: str) -> str:
        if name not in self.tools:
            return f"Error: unknown tool '{name}'"
        try:
            args = json.loads(arguments)
            result = self.tools[name](**args)
            return str(result)
        except Exception as e:
            return f"Error executing {name}: {e}"
    
    def get_schemas(self) -> List[Dict]:
        return self.schemas

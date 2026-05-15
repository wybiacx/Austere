
from typing import Callable, List, Dict
import json

from core.logger import get_logger, log_step

_logger = get_logger("tools")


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

    async def execute(self, name: str, arguments: str) -> str:
        if name not in self.tools:
            _logger.warning("unknown tool requested: %s", name)
            return f"Error: unknown tool '{name}'"
        try:
            args = json.loads(arguments)
            with log_step(_logger, f"tool:{name}", args_preview=str(args)[:200]):
                result = self.tools[name](**args)
            return str(result)
        except Exception as e:
            _logger.error("tool %s failed: %s", name, e)
            return f"Error executing {name}: {e}"

    def get_schemas(self) -> List[Dict]:
        return self.schemas

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from austere.core.llm.base import BaseLLM


class ModelRouter(Protocol):
    async def acquire(self, node_id: str, purpose: str) -> BaseLLM:
        pass


@dataclass
class SingleModelRouter:
    llm: BaseLLM

    async def acquire(self, node_id: str, purpose: str) -> BaseLLM:
        return self.llm

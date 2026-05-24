"""Mutable REPL state shared by command handlers and the loop."""

from dataclasses import dataclass


@dataclass
class ReplState:
    provider: str
    model_name: str
    stream: bool
    use_mcp: bool
    max_iters: int = 10

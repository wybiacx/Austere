"""Mutable REPL state shared by command handlers and the loop."""

from dataclasses import dataclass


@dataclass
class ReplState:
    provider: str
    model_name: str
    stream: bool
    use_mcp: bool
    current_mode: str = "react"
    max_iters: int = 10
    max_clarify: int = 3
    max_exec: int = 20
    reflection_rounds: int = 2


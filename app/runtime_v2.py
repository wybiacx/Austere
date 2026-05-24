"""core_v2 ReAct runtime装配for the REPL."""

from __future__ import annotations

from dataclasses import dataclass, field
import uuid

from core.llm.factory import LLMFactory
from core.tools.calculator import CALCULATOR_SCHEMA, calculator
from core.tools.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from core.tools.python_exec import RUN_PYTHON_SCHEMA, run_python
from core_v2.context import TiktokenCounter
from core_v2.context.builders.adaptive import (
    AdaptiveHistoryBuilder,
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
)
from core_v2.context.memory_store import MemoryStore
from core_v2.runtime.run import Run
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.policy import PolicyDecision, PolicyRule, PolicySet
from core_v2.tools.providers import (
    RiskLevel,
    build_mcp_provider,
    create_default_mcp_server_configs,
)
from core_v2.tools.providers.base import ToolProvider
from core_v2.tools.providers.local import LocalToolProvider

from app.config import ROLE_PROMPT


def _build_local_provider() -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        name="calculator",
        description=(
            "Safely evaluate a mathematical expression. Supports arithmetic, "
            "comparisons, math module functions, and simple builtins."
        ),
        parameters=CALCULATOR_SCHEMA,
        func=calculator,
    )
    provider.register(
        name="get_current_time",
        description="Get the current UTC date and time. Optionally accepts a strftime format string.",
        parameters=CURRENT_TIME_SCHEMA,
        func=get_current_time,
    )
    provider.register(
        name="run_python",
        description=(
            "Execute a Python code snippet and capture stdout/stderr. "
            "Use print() to output results."
        ),
        parameters=RUN_PYTHON_SCHEMA,
        func=run_python,
        risk=RiskLevel.RUNS_CODE,
    )
    return provider


def _build_default_policy() -> PolicySet:
    return PolicySet([
        PolicyRule(
            decision=PolicyDecision.REQUIRE_APPROVAL,
            risks=frozenset({RiskLevel.WRITES_FS, RiskLevel.RUNS_CODE, RiskLevel.DANGEROUS}),
            reason="This tool can modify state or execute code.",
            name="manual_approval_for_risky_tools",
        )
    ])


@dataclass
class AgentRuntimeV2:
    llm_config: dict
    use_mcp: bool
    mcp_mode: str = "sandbox"
    mcp_workspace: list[str] | None = None
    mcp_servers: list[str] | None = None
    max_steps: int = 30
    token_budget: int = 800000
    compact_threshold: float = 0.8
    force_compact: bool = False

    run: Run = field(init=False)
    memory: MemoryStore = field(init=False)
    llm: object = field(init=False, default=None)
    provider: ToolProvider = field(init=False, default=None)
    executor: ToolExecutor = field(init=False, default=None)
    approval_callback: object = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.run = self._new_run()
        self.memory = self.run.memory

    @staticmethod
    def _new_memory() -> MemoryStore:
        return MemoryStore()

    @classmethod
    def _new_run(cls) -> Run:
        return Run(id=str(uuid.uuid4()), memory=cls._new_memory())

    async def start(self, approval_callback) -> None:
        self.approval_callback = approval_callback
        self.llm = LLMFactory.create_llm(**self.llm_config)
        if self.use_mcp:
            configs = create_default_mcp_server_configs(
                servers=self.mcp_servers,
                mode=self.mcp_mode,
                workspace=self.mcp_workspace,
            )
            self.provider = await build_mcp_provider(configs)
        else:
            self.provider = _build_local_provider()
        self.executor = ToolExecutor(
            self.provider,
            policy=_build_default_policy(),
            approval_callback=approval_callback,
        )

    async def close(self) -> None:
        close = getattr(self.provider, "close", None)
        if close is None:
            return
        import asyncio
        import inspect

        result = close()
        if inspect.isawaitable(result):
            await result
        elif asyncio.iscoroutine(result):
            await result

    def clear_memory(self) -> None:
        self.run = self._new_run()
        self.memory = self.run.memory
        self.force_compact = False

    def begin_turn(self, user_input: str) -> Run:
        self.memory.append_message({"role": "user", "content": user_input})
        self.run.state.done = False
        self.run.state.current_node = None
        self.run.state.pending_tool_calls = []
        if self.force_compact:
            self.run.state.data["force_compact"] = True
            self.force_compact = False
        return self.run

    def build_context_builders(self) -> tuple[AdaptiveHistoryBuilder, AdaptiveHistoryBuilder]:
        counter = TiktokenCounter()
        llm_context = AdaptiveHistoryBuilder(
            token_budget=self.token_budget,
            token_counter=counter,
            compact_threshold=self.compact_threshold,
            system_prompt=ROLE_PROMPT,
            tools=self.executor.schemas(),
        )
        compact_context = AdaptiveHistoryBuilder(
            token_budget=self.token_budget,
            token_counter=counter,
            compact_threshold=self.compact_threshold,
            system_prompt=COMPACT_SYSTEM_PROMPT,
            task_message=COMPACT_TASK_MESSAGE,
        )
        return llm_context, compact_context

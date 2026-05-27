"""core_v2 ReAct runtime装配for the REPL."""

from __future__ import annotations

import inspect
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from app.config import ROLE_PROMPT
from core_v2.context import TiktokenCounter
from core_v2.context.builders.adaptive import (
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
    AdaptiveHistoryBuilder,
)
from core_v2.context.memory_store import MemoryStore
from core_v2.llm import LLMFactory
from core_v2.persistence import FileRunStore, RunSnapshot, restore_run, snapshot_run
from core_v2.runtime.run import Run
from core_v2.tools.builtins import build_local_provider
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.policy import PolicyDecision, PolicyRule, PolicySet
from core_v2.tools.providers import (
    RiskLevel,
    build_mcp_provider,
    create_default_mcp_server_configs,
)
from core_v2.tools.providers.base import ToolProvider


def _build_default_policy() -> PolicySet:
    return PolicySet(
        [
            PolicyRule(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                risks=frozenset({RiskLevel.WRITES_FS, RiskLevel.RUNS_CODE, RiskLevel.DANGEROUS}),
                reason="This tool can modify state or execute code.",
                name="manual_approval_for_risky_tools",
            )
        ]
    )


@dataclass
class AgentRuntimeV2:
    llm_config: dict
    use_mcp: bool
    mcp_mode: str = "sandbox"
    mcp_workspace: list[str] | None = None
    mcp_servers: list[str] | None = None
    max_steps: int = 30
    token_budget: int = 200000
    compact_threshold: float = 0.8
    force_compact: bool = False
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    autosave: bool = False
    run_store_path: str | Path = Path.home() / ".austere"

    run: Run = field(init=False)
    memory: MemoryStore = field(init=False)
    run_store: FileRunStore = field(init=False)
    llm: object = field(init=False, default=None)
    provider: ToolProvider = field(init=False, default=None)
    executor: ToolExecutor = field(init=False, default=None)
    approval_callback: object = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.run_store = FileRunStore(self.run_store_path)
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
                minimal_env=self.minimal_env,
                env_allow=self.env_allow,
            )
            self.provider = await build_mcp_provider(configs)
        else:
            self.provider = build_local_provider()
        self.executor = ToolExecutor(
            self.provider,
            policy=_build_default_policy(),
            approval_callback=approval_callback,
        )

    async def close(self) -> None:
        close = getattr(self.provider, "close", None)
        if close is None:
            return

        result = close()
        if inspect.isawaitable(result):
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

    def can_resume(self) -> bool:
        return not self.run.state.done and self.run.state.current_node is not None

    def snapshot(self, *, graph_name: str = "react", graph_version: int = 1) -> RunSnapshot:
        return snapshot_run(
            self.run,
            graph_name=graph_name,
            graph_version=graph_version,
        )

    def save_run(self, *, graph_name: str = "react", graph_version: int = 1) -> RunSnapshot:
        snapshot = self.snapshot(graph_name=graph_name, graph_version=graph_version)
        self.run_store.save(snapshot)
        return snapshot

    def checkpoint_run(self, _run: Run | None = None) -> None:
        if self.autosave:
            self.save_run()

    def list_saved_runs(self) -> list[RunSnapshot]:
        return self.run_store.list()

    def load_run(self, run_id: str) -> RunSnapshot:
        snapshot = self.run_store.load(run_id)
        self.run = restore_run(snapshot)
        self.memory = self.run.memory
        self.force_compact = False
        return snapshot

    def load_latest_run(self) -> RunSnapshot:
        snapshots = self.list_saved_runs()
        if not snapshots:
            raise FileNotFoundError("no saved runs")
        latest = max(snapshots, key=lambda snapshot: snapshot.updated_at)
        return self.load_run(latest.run_id)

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

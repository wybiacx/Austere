"""austere.core ReAct runtime装配for the REPL."""

from __future__ import annotations

import inspect
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from austere.app.config import ROLE_PROMPT
from austere.core.context import TiktokenCounter
from austere.core.context.builders.adaptive import (
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
    AdaptiveHistoryBuilder,
)
from austere.core.context.memory_store import MemoryStore
from austere.core.llm import LLMFactory
from austere.core.persistence import FileRunStore, RunSnapshot, restore_run, snapshot_run
from austere.core.runtime.human import (
    clear_human_state,
    is_awaiting_human,
    is_waiting_for_human,
    mark_human_input_ready,
)
from austere.core.runtime.interrupts import InterruptStateKey
from austere.core.runtime.plan import init_plan_state, mark_plan_canceled
from austere.core.runtime.run import Run
from austere.core.tools.builtins import build_local_provider
from austere.core.tools.call import ToolCall
from austere.core.tools.executor import ToolExecutor
from austere.core.tools.observation import ToolObservation
from austere.core.tools.policy import PolicyDecision, PolicyRule, PolicySet
from austere.core.tools.providers import (
    MCPServerConfig,
    RiskLevel,
    build_mcp_provider,
    create_default_mcp_server_configs,
)
from austere.core.tools.providers.base import ToolProvider
from austere.core.tools.result import ToolResult

_DEFAULT_CANCEL_REASON = "interrupted before execution"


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
    max_auto_steps: int | None = None
    max_steps: int | None = None
    token_budget: int = 200000
    compact_threshold: float = 0.8
    force_compact: bool = False
    minimal_env: bool = False
    env_allow: list[str] = field(default_factory=list)
    mcp_server_configs: list[MCPServerConfig] | None = None
    autosave: bool = False
    run_store_path: str | Path = Path.home() / ".austere"
    # PolicySet is built eagerly so the frontend can share it (e.g. Shift+Tab
    # flipping `policy.auto_approve` must update the same instance the
    # ToolExecutor consults).
    policy: PolicySet = field(default_factory=_build_default_policy)

    run: Run = field(init=False)
    memory: MemoryStore = field(init=False)
    run_store: FileRunStore = field(init=False)
    llm: object = field(init=False, default=None)
    provider: ToolProvider = field(init=False, default=None)
    executor: ToolExecutor = field(init=False, default=None)
    approval_callback: object = field(init=False, default=None)

    def __post_init__(self) -> None:
        if self.max_auto_steps is None:
            self.max_auto_steps = 100 if self.max_steps is None else self.max_steps
        elif self.max_steps is not None and self.max_steps != self.max_auto_steps:
            raise ValueError("max_steps is deprecated; pass max_auto_steps instead")
        if self.max_steps is not None:
            self.max_auto_steps = self.max_steps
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
            if self.mcp_server_configs is not None:
                configs = self.mcp_server_configs
            else:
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
            policy=self.policy,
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
        self._cancel_pending_tool_calls_before_new_input()
        awaiting_human = is_awaiting_human(self.run.state)
        if self.run.state.data.get("plan", {}).get("active"):
            mark_plan_canceled(self.run.state, "redirected by ordinary user input")
        self.memory.append_message({"role": "user", "content": user_input})
        self.run.state.done = False
        if awaiting_human:
            mark_human_input_ready(self.run.state)
            self.run.state.current_node = "human"
        else:
            clear_human_state(self.run.state)
            self.run.state.current_node = None
        if self.force_compact:
            self.run.state.data["force_compact"] = True
            self.force_compact = False
        return self.run

    def begin_plan_turn(self, user_input: str) -> Run:
        self._cancel_pending_tool_calls_before_new_input()
        self.memory.append_message(
            {"role": "user", "content": user_input},
            metadata={"node_id": "plan_request", "run_id": self.run.id, "plan": True, "plan_internal": True},
        )
        init_plan_state(self.run.state, user_input)
        self.run.state.done = False
        clear_human_state(self.run.state)
        self.run.state.current_node = "plan_draft"
        if self.force_compact:
            self.run.state.data["force_compact"] = True
            self.force_compact = False
        return self.run

    def _cancel_pending_tool_calls_before_new_input(self) -> str | None:
        # If a previous turn left unmatched tool_calls in pending state (e.g.
        # max_auto_steps hit while current_node="tools", or the user pressed Ctrl+C
        # right after the LLM emitted tool_calls), the assistant message with
        # tool_calls is already in memory but has no matching tool result.
        # OpenAI-shaped chat APIs reject that. Synthesize a denied
        # ToolObservation for each unmatched call with the real reason so the
        # history stays legal and the model can see why its plan was cut off.
        pending = list(self.run.state.pending_tool_calls)
        self.run.state.data.pop(InterruptStateKey.USER_STOP_REQUESTED.value, None)
        reason = self.run.state.data.pop(InterruptStateKey.CANCEL_REASON.value, None)
        if pending:
            self._record_canceled_tool_calls(pending, reason or _DEFAULT_CANCEL_REASON, self._pending_tool_node_id())
            self.run.state.pending_tool_calls = []
        return reason

    def _pending_tool_node_id(self) -> str:
        return self.run.state.current_node or "tools"

    def _pending_tool_metadata(self, node_id: str) -> dict[str, object]:
        metadata: dict[str, object] = {
            "node_id": node_id,
            "run_id": self.run.id,
            "synthetic": True,
        }
        if node_id == "plan_tools":
            metadata["plan_internal"] = True
        return metadata

    def _record_canceled_tool_calls(self, calls: list[ToolCall], reason: str, node_id: str) -> None:
        for call in calls:
            try:
                arguments = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {"_raw": call.arguments}
            observation = ToolObservation(
                tool_call_id=call.id,
                tool_name=call.name,
                arguments=arguments,
                result=ToolResult(
                    status="denied",
                    text=f"Tool execution was canceled: {reason}",
                    metadata={"canceled_by": "runtime", "reason": reason},
                ),
            )
            self.run.memory.append_tool_observation(
                observation,
                metadata=self._pending_tool_metadata(node_id),
            )

    def can_resume(self) -> bool:
        return (
            not self.run.state.done
            and self.run.state.current_node is not None
            and not is_waiting_for_human(self.run.state)
            and self.run.state.data.get("plan", {}).get("status") not in {"canceled", "deferred"}
        )

    def snapshot(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
        return snapshot_run(
            self.run,
            graph_name=graph_name,
            graph_version=graph_version,
        )

    def save_run(self, *, graph_name: str = "plannable_react", graph_version: int = 1) -> RunSnapshot:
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

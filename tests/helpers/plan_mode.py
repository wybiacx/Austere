"""Shared plan-mode fixtures: providers, executors, runtimes and scripted LLMs."""

from __future__ import annotations

import asyncio
import json

from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.persistence.plan_file import PLAN_URI_PREFIX, PlanFileStore
from austere.core.prompts.catalog import PLAN_STATE_HEADER
from austere.core.runtime.run import Run
from austere.core.tools.assembly.first_party import FirstPartyToolConfig
from austere.core.tools.contracts.provider import RiskLevel
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import (
    PolicySet,
    build_default_tool_policy,
)
from austere.core.tools.implementations.plan_mode import (
    EXIT_PLAN_MODE_TOOL,
    WRITE_PLAN_TOOL,
    build_plan_mode_provider,
)
from austere.core.tools.implementations.user_question import (
    ASK_USER_QUESTION_SCHEMA,
    ASK_USER_QUESTION_TOOL,
    ask_user_question,
    preflight_ask_user_question,
)
from austere.core.tools.providers.composite import CompositeToolProvider
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.llm_messages import llm_text


def _is_planning(messages) -> bool:
    prefix = f"<runtime-reminder>\n{PLAN_STATE_HEADER}\n"
    for message in reversed(messages):
        text = llm_text(message)
        if message.role == "user" and prefix in text:
            latest_state = text.rsplit(prefix, 1)[1]
            return latest_state.splitlines()[0] == "Mode: planning"
    return False


class _SilentReplUI:
    async def wait_for_stop_signal(self):
        await asyncio.Future()

    def print_info(self, message: str) -> None:
        pass

    def print_error(self, message: str) -> None:
        pass

    def print_notice(self, view) -> None:
        pass

    def print_blank(self) -> None:
        pass


def _provider(calls: list[str] | None = None) -> LocalToolProvider:
    calls = calls if calls is not None else []
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: calls.append(f"read:{path}") or "config",
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "write_file",
        "Write a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: calls.append(f"write:{path}") or "wrote",
        risk=RiskLevel.WRITES_FS,
    )
    provider.register(
        ASK_USER_QUESTION_TOOL,
        "Ask the user a question.",
        ASK_USER_QUESTION_SCHEMA,
        ask_user_question,
        risk=RiskLevel.USER_INPUT,
        preflight=preflight_ask_user_question,
    )
    provider.register(
        "web_search",
        "Search the web.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        lambda query: calls.append(f"network:{query}") or "searched",
        risk=RiskLevel.NETWORK,
    )
    provider.register(
        "bash_output",
        "Read new output from a background bash task.",
        {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        lambda task_id: calls.append(f"bash_output:{task_id}") or "output",
        risk=RiskLevel.READS_FS,
    )
    return provider


def _plan_provider(data_provider, *, plan_files: PlanFileStore | None = None, run_id: str = "run_plan"):
    return build_plan_mode_provider(
        data_provider,
        plan_files=plan_files or PlanFileStore(None),
        current_run_id=lambda: run_id,
    )


def _plan_executor(
    run: Run,
    calls: list[str] | None = None,
    *,
    plan_files: PlanFileStore | None = None,
    policy: PolicySet | None = None,
    approval_callback=None,
    user_question_callback=None,
) -> ToolExecutor:
    provider = CompositeToolProvider(
        [
            _provider(calls),
            build_plan_mode_provider(
                lambda: run.state.data,
                plan_files=plan_files or PlanFileStore(None),
                current_run_id=lambda: run.id,
            ),
        ]
    )
    return ToolExecutor(
        provider,
        policy=policy or build_default_tool_policy(),
        approval_callback=approval_callback,
        user_question_callback=user_question_callback,
        plan_state_provider=lambda: run.state,
    )


def _runtime(tmp_path, llm=None, calls: list[str] | None = None) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=tmp_path / "runs",
        instructions=InstructionBundle(),
    )
    runtime.models.router = SingleModelRouter(llm or PlanFlowLLM())
    runtime.tooling.executor = _plan_executor(runtime.run, calls, plan_files=runtime.plan_file_store)
    return runtime


def _plan_text(version: int) -> str:
    if version == 1:
        return "Plan v1\n1. Read config\n2. Call API"
    return "Plan v2\n1. Read config\n2. Call API with retry"


def _tool_call_chunks(tool_id: str, name: str, arguments: dict, *, index: int = 0):
    return [
        StreamChunk(delta_type="tool_call", tool_index=index, tool_id=tool_id),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_name=name),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_args=json.dumps(arguments)),
    ]


class PlanFlowLLM:
    """Plan-mode aware fake: read → write_plan → exit_plan_mode() → execute.

    The plan document travels through the plan file, so a denied exit (with
    reviewer feedback in the transcript) triggers a rewrite before the next
    argumentless exit_plan_mode call."""

    def __init__(self):
        self.calls = []

    async def generate_stream(self, messages, tools=None, **kwargs):
        system = llm_text(messages[0])
        self.calls.append((system, messages, tools, kwargs))
        transcript = "\n".join(str(llm_text(message) or "") for message in messages)
        if _is_planning(messages):
            chunks = []
            if not any(message.role == "tool" for message in messages):
                chunks = _tool_call_chunks("read_1", "read_file", {"path": "config.toml"})
            elif f"wrote {PLAN_URI_PREFIX}" not in transcript:
                chunks = _tool_call_chunks("write_1", WRITE_PLAN_TOOL, {"content": _plan_text(1)})
            elif "add retry logic" in transcript and f"rewrote {PLAN_URI_PREFIX}" not in transcript:
                chunks = _tool_call_chunks("write_2", WRITE_PLAN_TOOL, {"content": _plan_text(2)})
            else:
                chunks = _tool_call_chunks("exit_1", EXIT_PLAN_MODE_TOOL, {})
            for chunk in chunks:
                yield chunk
        else:
            yield StreamChunk(delta_type="text", text="executing approved plan")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _first_party_plan_config(tmp_path, **overrides) -> FirstPartyToolConfig:
    settings = {
        "tool_mode": "host",
        "workspace": [str(tmp_path)],
        "plan_state_provider": dict,
        "plan_file_store": PlanFileStore(None),
        "current_run_id": lambda: "run_assembly",
    }
    settings.update(overrides)
    return FirstPartyToolConfig(**settings)

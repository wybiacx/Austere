#!/usr/bin/env python3
"""core_v2 ReAct playground (M3: adaptive context + compact gate).

Usage:
  PYTHONPATH=. uv run python tests/v2/react_playground.py
  PYTHONPATH=. uv run python tests/v2/react_playground.py --provider openrouter
  PYTHONPATH=. uv run python tests/v2/react_playground.py --provider local --model Qwen3.6-27B
  PYTHONPATH=. uv run python tests/v2/react_playground.py --tools mcp
  PYTHONPATH=. uv run python tests/v2/react_playground.py --tools mcp --mcp-mode host --mcp-workspace /home/user/projects
  PYTHONPATH=. uv run python tests/v2/react_playground.py --token-budget 16000 --compact-threshold 0.8

Commands:
  /exit, /quit    Exit
  /messages       Print memory items
  /artifacts      Print artifacts stored by completed runs
  /tools          Print available tools
  /approval       Toggle manual/auto approval
  /clear          Clear conversation memory
  /stats          Print run/step usage
  /compact        Force conversation compaction on next turn
  /summary        Print latest conversation summary
  /context        Print next gate/LLM ContextWindow info
  /help           Show commands
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../.."))

from app.config import ROLE_PROMPT, resolve_config
from core.llm.factory import LLMFactory
from core.tools.calculator import CALCULATOR_SCHEMA, calculator
from core.tools.datetime_tool import CURRENT_TIME_SCHEMA, get_current_time
from core.tools.python_exec import RUN_PYTHON_SCHEMA, run_python
from core_v2.agents import build_react_graph
from core_v2.context import TiktokenCounter
from core_v2.context.builders.adaptive import (
    AdaptiveHistoryBuilder,
    COMPACT_SYSTEM_PROMPT,
    COMPACT_TASK_MESSAGE,
)
from core_v2.context.memory_store import ItemKind, MemoryStore
from core_v2.orchestration.engine import GraphEngine
from core_v2.runtime.event import Event, EventKind
from core_v2.runtime.run import Run
from core_v2.tools import ToolApprovalResult
from core_v2.tools.executor import ToolExecutor
from core_v2.tools.policy import PolicyDecision, PolicyRule, PolicySet
from core_v2.tools.providers import (
    RiskLevel,
    build_mcp_provider,
    create_default_mcp_server_configs,
)
from core_v2.tools.providers.base import ToolProvider
from core_v2.tools.providers.local import LocalToolProvider


_THINKING = "\033[2m\033[48;5;235m"
_TOOL_CALL = "\033[33m"
_TOOL_RESULT = "\033[36m"
_POLICY = "\033[35m"
_COMPACT = "\033[32m"
_RESET = "\033[0m"


@dataclass
class PlaygroundState:
    memory: MemoryStore
    runs: list[Run] = field(default_factory=list)
    auto_approve: bool = False
    force_compact: bool = False
    token_budget: int = 8000
    compact_threshold: float = 0.8


def _build_provider() -> LocalToolProvider:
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


def _build_policy() -> PolicySet:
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


def _format_invocation(invocation) -> str:
    return f"{invocation.tool_name}({invocation.arguments})"


def _approval_callback(state: PlaygroundState):
    def approve(invocation) -> ToolApprovalResult:
        if state.auto_approve:
            print(f"{_POLICY}[Approval] auto-approved {_format_invocation(invocation)}{_RESET}")
            return ToolApprovalResult(approved=True)

        print(f"\n{_POLICY}[Approval Required] {_format_invocation(invocation)}{_RESET}")
        print("Approve? [a]pprove / [d]eny stop / [f]eedback replan")
        while True:
            choice = input("Approval> ").strip().lower()
            if choice in ("a", "approve", "y", "yes"):
                return ToolApprovalResult(approved=True)
            if choice in ("d", "deny", "n", "no"):
                return ToolApprovalResult(approved=False, continue_batch=False, continue_graph=False)
            if choice in ("f", "feedback"):
                feedback = input("Feedback> ").strip()
                return ToolApprovalResult(
                    approved=False,
                    feedback=feedback,
                    continue_batch=False,
                    continue_graph=True,
                )
            print("Choose a, d, or f.")

    return approve


def _parse_csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [part.strip() for part in value.split(",") if part.strip()]


async def build_tool_executor(
    state: PlaygroundState,
    *,
    tools: str,
    mcp_mode: str,
    mcp_servers: str | None,
    mcp_workspace: str | None,
) -> tuple[ToolExecutor, ToolProvider]:
    if tools == "local":
        provider: ToolProvider = _build_provider()
    elif tools == "mcp":
        configs = create_default_mcp_server_configs(
            servers=_parse_csv(mcp_servers),
            mode=mcp_mode,
            workspace=_parse_csv(mcp_workspace),
        )
        provider = await build_mcp_provider(configs)
    else:
        raise ValueError(f"Unknown tool backend: {tools}")

    return ToolExecutor(
        provider,
        policy=_build_policy(),
        approval_callback=_approval_callback(state),
    ), provider


async def close_tool_provider(provider: ToolProvider) -> None:
    close = getattr(provider, "close", None)
    if close is None:
        return
    result = close()
    if asyncio.iscoroutine(result):
        await result


def _new_memory() -> MemoryStore:
    memory = MemoryStore()
    memory.append_message({"role": "system", "content": ROLE_PROMPT})
    return memory


def _print_help() -> None:
    print("Commands:")
    print("  /exit, /quit    Exit")
    print("  /messages       Print memory items")
    print("  /artifacts      Print artifacts stored by completed runs")
    print("  /tools          Print available tools")
    print("  /approval       Toggle manual/auto approval")
    print("  /clear          Clear conversation memory")
    print("  /stats          Print run/step usage")
    print("  /compact        Force conversation compaction on next turn")
    print("  /summary        Print latest conversation summary")
    print("  /context        Print next gate/LLM ContextWindow info")
    print("  /help           Show commands")


def _print_messages(memory: MemoryStore) -> None:
    items = list(memory.items())
    print(f"\n--- Memory ({len(items)} items) ---")
    for i, item in enumerate(items):
        content = item.content
        if item.kind == ItemKind.SUMMARY:
            text = str(content)
            print(f"[{i}] {_COMPACT}SUMMARY{_RESET}: {text[:300]}")
            continue
        if item.kind == ItemKind.TOOL_RESULT:
            observation = content
            print(
                f"[{i}] tool {observation.tool_name} id={observation.tool_call_id} "
                f"status={observation.result.status}: {observation.result.text[:300]}"
            )
            if observation.result.artifacts:
                summaries = [artifact.summary() for artifact in observation.result.artifacts]
                print(f"    artifacts: {summaries}")
            continue
        if item.kind == ItemKind.ARTIFACT:
            print(f"[{i}] artifact: {content.summary()} metadata={item.metadata}")
            continue
        if item.kind != ItemKind.MESSAGE:
            print(f"[{i}] {item.kind}: {str(content)[:240]}")
            continue

        role = content.get("role", "")
        text = str(content.get("content", ""))
        if role == "assistant" and content.get("tool_calls"):
            calls = [
                (tc["function"]["name"], tc["function"].get("arguments", ""))
                for tc in content["tool_calls"]
            ]
            print(f"[{i}] assistant -> tool_calls: {calls}")
        elif role == "tool":
            print(f"[{i}] tool id={content.get('tool_call_id')}: {text[:300]}")
        else:
            print(f"[{i}] {role}: {text[:300]}")
    print()


def _iter_artifacts(runs: list[Run]):
    for run in runs:
        for artifact in run.artifacts.list():
            yield run, artifact


def _print_artifacts(runs: list[Run]) -> None:
    artifacts = list(_iter_artifacts(runs))
    print(f"\n--- Artifacts ({len(artifacts)}) ---")
    for i, (run, artifact) in enumerate(artifacts):
        content = artifact.content
        if isinstance(content, str):
            content_preview = content[:160]
        elif content is None:
            content_preview = ""
        else:
            content_preview = repr(content)[:160]
        print(
            f"[{i}] run={run.id} id={artifact.id} name={artifact.name} "
            f"kind={artifact.kind} mime={artifact.mime_type} uri={artifact.uri}"
        )
        if content_preview:
            print(f"    content: {content_preview}")
    print()


def _print_tools(executor: ToolExecutor) -> None:
    definitions = executor.provider.list()
    print(f"\n--- Tools ({len(definitions)}) ---")
    for definition in definitions:
        print(
            f"- {definition.name}  provider={definition.provider or '-'} "
            f"risk={definition.risk.value}: {definition.description}"
        )
    print()


def _print_summary(memory: MemoryStore) -> None:
    latest = memory.latest_summary()
    if latest is None:
        print("No summary yet.\n")
        return
    print(f"\n--- Latest Summary (id={latest.id}) ---")
    print(latest.content)
    print()


async def _print_context(memory: MemoryStore, state: PlaygroundState, executor: ToolExecutor) -> None:
    """Print the context window that the ReAct gate would inspect."""
    builder = AdaptiveHistoryBuilder(
        token_budget=state.token_budget,
        token_counter=TiktokenCounter(),
        compact_threshold=state.compact_threshold,
        tools=executor.schemas(),
    )
    window = await builder.build(memory, node_id="gate", run_id=None)
    report = window.truncation_report
    overflow_tokens = report.overflow_tokens if report else 0
    would_compact = state.force_compact or overflow_tokens > 0

    # Find latest summary and split point
    latest = memory.latest_summary()
    before: list = []
    after: list = []
    summary_text: str | None = None

    if latest and isinstance(latest.content, str):
        summary_text = latest.content
        # Items up to and including the summary
        saw_summary = False
        for item in memory.items():
            if not saw_summary:
                before.append(item)
                if item.id == latest.id:
                    saw_summary = True
            else:
                after.append(item)
    else:
        before = []
        after = list(memory.items())

    print(f"\n--- Next Gate Context Window ---")
    print(f"Memory items: {len(memory)} total")
    print(
        f"Estimated tokens: {window.estimated_tokens} "
        f"(overflow={overflow_tokens}, threshold={state.compact_threshold}, budget={state.token_budget})"
    )
    print(f"Gate route: {'compact' if would_compact else 'llm'}")
    if state.force_compact:
        print("Reason: force_compact flag is set")
    elif overflow_tokens > 0:
        print("Reason: context exceeds compact threshold")

    if summary_text:
        print(f"\n  [{_COMPACT}SUMMARY{_RESET}] (covers {len(before)} items, id={latest.id})")
        for line in summary_text[:800].split("\n"):
            print(f"    {line}")
        if len(summary_text) > 800:
            print(f"    ... ({len(summary_text) - 800} more chars)")

    print(f"\n  [AFTER SUMMARY] {len(after)} items → projected into context:")
    for item in after:
        if item.kind == ItemKind.MESSAGE:
            role = item.content.get("role", "?")
            text = str(item.content.get("content", ""))[:120]
            tc = item.content.get("tool_calls")
            if tc:
                names = [t["function"]["name"] for t in tc]
                text = f"tool_calls: {names}"
            print(f"    [{item.kind}] {role}: {text}")
        elif item.kind == ItemKind.TOOL_RESULT:
            obs = item.content
            print(f"    [{item.kind}] {obs.tool_name} status={obs.result.status}: {obs.result.text[:120]}")
        elif item.kind == ItemKind.SUMMARY:
            print(f"    [{item.kind}] {str(item.content)[:120]}")
        elif item.kind == ItemKind.ARTIFACT:
            print(f"    [{item.kind}] {item.content.summary()[:120]}")
        else:
            print(f"    [{item.kind}] {str(item.content)[:120]}")
    print()

    # Show what was compacted away (before summary, if any)
    if before and summary_text:
        print(f"  [COMPACTED AWAY] {len(before)} items covered by summary:")
        for item in before:
            kind = item.kind.value if hasattr(item.kind, 'value') else str(item.kind)
            print(f"    [{kind}] (excluded from context)")
        print()


def _print_stats(runs: list[Run], memory: MemoryStore, state: PlaygroundState) -> None:
    steps = [step for run in runs for step in run.state.steps]
    artifacts = [artifact for run in runs for artifact in run.artifacts.list()]
    summary_count = len(list(memory.items(kind=ItemKind.SUMMARY)))
    total_tokens = sum(step.usage.total_tokens for step in steps)
    print(
        f"Runs: {len(runs)}  |  Steps: {len(steps)}  |  "
        f"Memory items: {len(memory)}  |  Artifacts: {len(artifacts)}  |  "
        f"Summaries: {summary_count}  |  Tokens: {total_tokens:,}"
    )
    print(f"Context: budget={state.token_budget} threshold={state.compact_threshold}")
    if steps:
        by_node: dict[str, int] = {}
        for step in steps:
            by_node[step.node_id] = by_node.get(step.node_id, 0) + 1
        print(f"Steps by node: {by_node}")

        # Show TruncationReport from the last step
        last_step = steps[-1]
        report = last_step.inputs.truncation_report
        if report and report.original_tokens > 0:
            print(f"Last step tokens: {report.original_tokens} (overflow={report.overflow_tokens})")


def _format_tool_args(payload: dict) -> str:
    name = payload.get("name", "")
    args = payload.get("arguments", {})
    return f"{name}({args})"


def _on_event(event: Event) -> None:
    kind = event.kind
    payload = event.payload
    if kind == EventKind.TEXT_DELTA:
        print(payload.get("text", ""), end="", flush=True)
    elif kind == EventKind.THINKING_DELTA:
        print(f"{_THINKING}{payload.get('text', '')}{_RESET}", end="", flush=True)
    elif kind == EventKind.TOOL_CALL_STARTED:
        print(f"\n{_TOOL_CALL}[Tool Call] {_format_tool_args(payload)}{_RESET}")
    elif kind == EventKind.POLICY_DECIDED:
        decision = payload.get("decision", "")
        reason = payload.get("reason", "")
        print(f"{_POLICY}[Policy] {payload.get('name', '')}: {decision} {reason}{_RESET}")
    elif kind == EventKind.APPROVAL_REQUIRED:
        print(f"{_POLICY}[Approval Required] {payload.get('name', '')}: {payload.get('reason', '')}{_RESET}")
    elif kind == EventKind.TOOL_INVOCATION_STARTED:
        print(f"{_TOOL_CALL}[Tool Invoke] {_format_tool_args(payload)}{_RESET}")
    elif kind == EventKind.TOOL_INVOCATION_FAILED:
        print(f"{_TOOL_RESULT}[Tool Failed] {payload.get('text', '')}{_RESET}")
    elif kind == EventKind.TOOL_INVOCATION_COMPLETED:
        print(f"{_TOOL_RESULT}[Tool Invoke Done] {payload.get('status', '')}{_RESET}")
    elif kind == EventKind.TOOL_CALL_COMPLETED:
        print(f"{_TOOL_RESULT}[Tool Result] {payload.get('text', '')}{_RESET}")
    elif kind == EventKind.TOOL_DENIED:
        print(f"\n[Tool Denied] {payload.get('name', '')}: {payload.get('text', '')}")
    elif kind == EventKind.NODE_FAILED:
        print(f"\n[Node Failed] {payload}")
    elif kind == EventKind.NODE_STARTED and event.node_id == "compact":
        print(f"\n{_COMPACT}┌─[Compact] summarizing conversation...{_RESET}")
    elif kind == EventKind.NODE_COMPLETED and event.node_id == "compact":
        print(f"{_COMPACT}└─[Compact] done — summary saved to memory{_RESET}\n")


async def _run_turn(
    state: PlaygroundState,
    *,
    llm,
    executor: ToolExecutor,
    user_input: str,
    max_steps: int,
) -> None:
    state.memory.append_message({"role": "user", "content": user_input})
    run = Run(id=str(uuid.uuid4()), memory=state.memory)

    counter = TiktokenCounter()
    llm_context = AdaptiveHistoryBuilder(
        token_budget=state.token_budget,
        token_counter=counter,
        compact_threshold=state.compact_threshold,
        tools=executor.schemas(),
    )
    compact_context = AdaptiveHistoryBuilder(
        token_budget=state.token_budget,
        token_counter=counter,
        compact_threshold=state.compact_threshold,
        system_prompt=COMPACT_SYSTEM_PROMPT,
        task_message=COMPACT_TASK_MESSAGE,
    )
    graph = build_react_graph(llm, executor, llm_context=llm_context, compact_context=compact_context)

    if state.force_compact:
        run.state.data["force_compact"] = True
        state.force_compact = False

    engine = GraphEngine(max_steps=max_steps)
    await engine.run(graph, run, on_event=_on_event)
    state.runs.append(run)
    print()


async def interactive_loop(provider: str, model: str | None, max_steps: int) -> None:
    await interactive_loop_with_tools(
        provider,
        model,
        max_steps,
        tools="local",
        mcp_mode="sandbox",
        mcp_servers=None,
        mcp_workspace=None,
        auto_approve=False,
        token_budget=8000,
        compact_threshold=0.8,
    )


async def interactive_loop_with_tools(
    provider: str,
    model: str | None,
    max_steps: int,
    *,
    tools: str,
    mcp_mode: str,
    mcp_servers: str | None,
    mcp_workspace: str | None,
    auto_approve: bool,
    token_budget: int,
    compact_threshold: float,
) -> None:
    llm_config = resolve_config(provider, model)
    llm = LLMFactory.create_llm(**llm_config)
    state = PlaygroundState(
        memory=_new_memory(),
        auto_approve=auto_approve,
        token_budget=token_budget,
        compact_threshold=compact_threshold,
    )
    executor, tool_provider = await build_tool_executor(
        state,
        tools=tools,
        mcp_mode=mcp_mode,
        mcp_servers=mcp_servers,
        mcp_workspace=mcp_workspace,
    )

    print(f"\n{'=' * 56}")
    print("  core_v2 ReAct Playground (M3: adaptive context + compact)")
    print(f"  Provider: {llm_config['provider']}")
    print(f"  Model:    {llm.model_name}")
    print(f"  Tools:    {tools} ({len(executor.schemas())} schemas)")
    print(f"  Context:  budget={state.token_budget} threshold={state.compact_threshold}")
    print(f"  Approval: {'auto' if state.auto_approve else 'manual'}")
    print("  Type /help for commands, /exit to quit")
    print(f"{'=' * 56}\n")

    try:
        while True:
            try:
                user_input = input("You> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("Goodbye!")
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                cmd = user_input.lower().split()[0]
                if cmd in ("/exit", "/quit"):
                    print("Goodbye!")
                    break
                if cmd == "/messages":
                    _print_messages(state.memory)
                    continue
                if cmd == "/artifacts":
                    _print_artifacts(state.runs)
                    continue
                if cmd == "/tools":
                    _print_tools(executor)
                    continue
                if cmd == "/approval":
                    state.auto_approve = not state.auto_approve
                    print(f"Approval mode: {'auto' if state.auto_approve else 'manual'}\n")
                    continue
                if cmd == "/clear":
                    state.memory = _new_memory()
                    state.runs.clear()
                    print("Conversation cleared.\n")
                    continue
                if cmd == "/stats":
                    _print_stats(state.runs, state.memory, state)
                    print()
                    continue
                if cmd == "/compact":
                    state.force_compact = True
                    print("Will compact conversation on next turn.\n")
                    continue
                if cmd == "/summary":
                    _print_summary(state.memory)
                    continue
                if cmd == "/context":
                    await _print_context(state.memory, state, executor)
                    continue
                if cmd == "/help":
                    _print_help()
                    print()
                    continue
                print(f"Unknown command: {cmd}. Type /help for available commands.\n")
                continue

            try:
                await _run_turn(
                    state,
                    llm=llm,
                    executor=executor,
                    user_input=user_input,
                    max_steps=max_steps,
                )
            except Exception as exc:
                print(f"\n[ERROR] {exc}\n")
    finally:
        await close_tool_provider(tool_provider)


def main() -> None:
    parser = argparse.ArgumentParser(description="core_v2 ReAct playground (M3 compact gate)")
    parser.add_argument("--provider", default="deepseek", choices=["deepseek", "openrouter", "local"])
    parser.add_argument("--model", default=None, help="Model name")
    parser.add_argument("--max-steps", type=int, default=30, help="Max graph steps per turn")
    parser.add_argument("--tools", default="local", choices=["local", "mcp"], help="Tool backend")
    parser.add_argument("--mcp-mode", default="sandbox", choices=["sandbox", "host"], help="MCP server mode")
    parser.add_argument("--mcp-servers", default=None, help="Comma-separated MCP servers: safe,filesystem,bash")
    parser.add_argument("--mcp-workspace", default=None, help="Comma-separated MCP host workspace paths")
    parser.add_argument("--auto-approve", action="store_true", help="Auto-approve tools requiring approval")
    parser.add_argument("--token-budget", type=int, default=8000, help="Context token budget")
    parser.add_argument("--compact-threshold", type=float, default=0.8, help="Compact trigger threshold (0.0-1.0)")
    args = parser.parse_args()

    asyncio.run(
        interactive_loop_with_tools(
            args.provider,
            args.model,
            args.max_steps,
            tools=args.tools,
            mcp_mode=args.mcp_mode,
            mcp_servers=args.mcp_servers,
            mcp_workspace=args.mcp_workspace,
            auto_approve=args.auto_approve,
            token_budget=args.token_budget,
            compact_threshold=args.compact_threshold,
        )
    )


if __name__ == "__main__":
    main()

"""Live-vs-replay parity fixture: one real conversation, rendered twice.

The same scripted session runs through a real `AgentSession` + SQLite run
store with a real `TerminalAdapter` as its event sink (the live rendering).
The persisted run is then restored the way a cross-process `/resume` restores
it and rendered through `build_replay_view` + `print_run_replay` (the replay
rendering). Comparing the two is how display drift between live use and
resume/rollback becomes visible instead of anecdotal.

Clocks: turn and tool durations come from `time.monotonic()` in the session
and the provider invoker. Both are swapped for a stepping clock so the
durations are deterministic (a fixed step per call, so call counts — not wall
time — decide them).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import tempfile
from collections.abc import Callable, Sequence
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from austere.app.replay import build_replay_view
from austere.app.runtime import AgentRuntimeV2
from austere.app.session import AgentSession
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.persistence import restore_run
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.safety import SafetyReviewResult, SafetyVerdict
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.flow.policy import ApprovalMode, build_default_tool_policy
from austere.core.tools.providers.local import LocalToolProvider
from austere.tui.adapter import TerminalAdapter
from austere.tui.screens import print_user_message
from austere.tui.stream import print_run_replay, reset_event_stream_v2

_CLOCK_STEP_SECONDS = 1.5


def _tool_call(index: int, call_id: str, name: str, arguments: dict) -> list[StreamChunk]:
    return [
        StreamChunk(delta_type="tool_call", tool_index=index, tool_id=call_id),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_name=name),
        StreamChunk(delta_type="tool_call", tool_index=index, tool_args=json.dumps(arguments, ensure_ascii=False)),
    ]


class _ScriptedLLM:
    """Plays back one scripted response per model call, in order."""

    def __init__(self, responses: list[list[StreamChunk]]):
        self._responses = iter(responses)

    async def generate_stream(self, messages, tools=None, **kwargs):
        for chunk in next(self._responses):
            yield chunk
        yield StreamChunk(delta_type="done", usage={"total_tokens": 1})


def _text(text: str) -> list[StreamChunk]:
    return [StreamChunk(delta_type="text", text=text)]


_BASH_ARGS = {"command": "uv run pytest -q", "explanation": "确认没回归"}
_FAILING_BASH_ARGS = {"command": "uv run pytest tests/test_timeout.py -q", "explanation": "复现超时"}

# Two user turns: reads batched, a failing then a passing command, prose around.
PARITY_PROMPTS = ("帮我看看超时报错", "下一轮：把配置改成 60 秒")
_RESPONSES = [
    _text("先读一下相关文件。")
    + _tool_call(0, "read_1", "read_file", {"path": "src/config.py"})
    + _tool_call(1, "read_2", "read_file", {"path": "src/client.py"}),
    _tool_call(0, "bash_1", "bash", _FAILING_BASH_ARGS),
    _tool_call(0, "bash_2", "bash", _BASH_ARGS),
    _text("问题在超时配置，已经确认修复。"),
    _text("好的，这就改。"),
]


def _bash(command: str, explanation: str = "") -> str:
    if "test_timeout" in command:
        return "FAILED tests/test_timeout.py::test_slow - TimeoutError\n1 failed, 11 passed in 4.02s\n[exit code: 1]"
    return "42 passed in 3.21s\n[exit code: 0]"


def _provider(*, gated_bash: bool = False) -> LocalToolProvider:
    provider = LocalToolProvider()
    provider.register(
        "read_file",
        "Read a file.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        lambda path: f"contents of {path}",
        risk=RiskLevel.READS_FS,
    )
    provider.register(
        "bash",
        "Run a command.",
        {
            "type": "object",
            "properties": {"command": {"type": "string"}, "explanation": {"type": "string"}},
            "required": ["command"],
        },
        _bash,
        # Gated: a real command tool that needs approval (and, under
        # auto_edits, a safety review first).
        risk=RiskLevel.RUNS_CODE if gated_bash else RiskLevel.READS_FS,
        category=ToolCategory.EXECUTION if gated_bash else None,
    )
    return provider


class _ScriptedSafetyReviewer:
    """Returns a fixed verdict per command (no model behind it)."""

    def __init__(self, verdicts: dict[str, SafetyVerdict]):
        self._verdicts = verdicts

    async def review(self, invocation, *, profile=None) -> SafetyReviewResult:
        verdict = self._verdicts.get(str(invocation.arguments.get("command", "")), SafetyVerdict.UNCERTAIN)
        return SafetyReviewResult(verdict=verdict, reason="scripted verdict", model="reviewer")


def _runtime(
    root: Path,
    responses: list[list[StreamChunk]],
    *,
    adapter: TerminalAdapter,
    gated: bool = False,
    safety_verdicts: dict[str, SafetyVerdict] | None = None,
) -> AgentRuntimeV2:
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        run_store_path=root / "runs",
        instructions=InstructionBundle(),
    )
    # The CLI saves every node boundary; without it nothing reaches the store
    # and there is no cross-process restore to compare against.
    runtime.options.autosave = True
    runtime.models.router = SingleModelRouter(_ScriptedLLM(responses))
    policy = build_default_tool_policy()
    if safety_verdicts is not None:
        policy.approval_mode = ApprovalMode.AUTO_EDITS
    runtime.tooling.executor = ToolExecutor(
        _provider(gated_bash=gated),
        policy=policy,
        approval_callback=adapter.request_tool_approval if gated else None,
        safety_reviewer=_ScriptedSafetyReviewer(safety_verdicts) if safety_verdicts is not None else None,
    )
    return runtime


@contextmanager
def _scripted_approvals(choices: Sequence[str]):
    """Answer approval menus in order, as the persistent full-screen app
    shows them: the panel lives in the transient docked region (a captured
    header), never in scrollback — only the decision record is committed."""
    answers = iter(choices)

    async def select(self, *args, **kwargs):
        return next(answers)

    with (
        mock.patch.object(TerminalAdapter, "_select_prompt", select),
        mock.patch("austere.tui.approval._approval_panel_header", lambda *args, **kwargs: ""),
    ):
        yield


@contextmanager
def _stable_done_word_keys():
    """The completion word is keyed on the event's run id and ts (D50) —
    a random uuid and wall time in a real session. Key both sides on the
    event's own (stepped, deterministic) payload instead: live and replay
    still key the same event the same way, which is what parity checks."""

    def key(event):
        return f"{event.payload.get('duration_ms')}:{event.payload.get('outcome')}"

    with mock.patch("austere.tui.adapter.done_word_key", key), mock.patch("austere.tui.stream.turn.done_word_key", key):
        yield


@contextmanager
def _stepping_clocks():
    # Rebind the modules' `time` name, never `time.monotonic` itself: the
    # global function also feeds asyncio, whose call count is not stable.
    ticks = itertools.count()
    clock = SimpleNamespace(monotonic=lambda: next(ticks) * _CLOCK_STEP_SECONDS)
    with (
        mock.patch("austere.app.session.time", clock),
        mock.patch("austere.core.tools.flow.provider_invoker.time", clock),
    ):
        yield


async def _run_live(runtime: AgentRuntimeV2, prompts: tuple[str, ...], adapter: TerminalAdapter) -> None:
    session = AgentSession(runtime, events=adapter)
    for prompt in prompts:
        adapter._begin_turn()
        print_user_message(prompt)
        await session.submit_message(prompt)
        adapter._end_turn()


def render_parity(
    *,
    prompts: tuple[str, ...] = PARITY_PROMPTS,
    responses: list[list[StreamChunk]] | None = None,
    between: Callable[[], None] = lambda: None,
    approvals: Sequence[str] | None = None,
    safety_verdicts: dict[str, SafetyVerdict] | None = None,
) -> None:
    """Run the scripted conversation once, printing its live rendering, then
    `between()`, then the rendering of the same run after a cross-process
    restore. One run feeds both, so every difference is display drift.

    `approvals` gates the bash tool behind the approval menu and answers it
    in order (`approve` / `cancel_to_human`); `safety_verdicts` additionally
    runs each command past a scripted safety reviewer (auto_edits mode).
    """
    responses = responses if responses is not None else _RESPONSES
    gated = approvals is not None
    with ExitStack() as stack:
        root = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(_stepping_clocks())
        stack.enter_context(_stable_done_word_keys())
        if gated:
            stack.enter_context(_scripted_approvals(approvals))
        adapter = TerminalAdapter()
        runtime = _runtime(Path(root), list(responses), adapter=adapter, gated=gated, safety_verdicts=safety_verdicts)
        asyncio.run(_run_live(runtime, prompts, adapter))
        between()
        restored = restore_run(runtime.run_store.load(runtime.run.id))
        records = runtime.tool_journal.records_for_run(restored.id)
        reset_event_stream_v2()
        print_run_replay(build_replay_view(restored, tool_records=records))

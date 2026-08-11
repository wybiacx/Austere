"""Structural witnesses for the app↔tui layering contract.

`austere.app.runners` must stay TUI-free so headless callers can use it, and
`austere.tui.renderer` must consume view models only. If anyone reaches across
either direction, one of these tests fails.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from austere.app.interactions import DENY_USER_INTERACTION_PORT
from austere.app.runners import run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.runtime.human import is_awaiting_human
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider

# 源码扫描必须独立于进程 cwd：收集顺序不该决定这个断言能否成立。
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_tui_renderer_does_not_reach_into_runtime_or_history_objects():
    source = (REPO_ROOT / "austere/tui/renderer.py").read_text(encoding="utf-8")

    forbidden = [
        "runtime.",
        "history.items",
        "list_saved_runs",
        "executor.provider",
        "HistoryItemKind",
        "HistoryStore",
        "Run)",
    ]
    assert [token for token in forbidden if token in source] == []


class _FinalOnlyLLM:
    async def generate_stream(self, messages, tools=None):
        yield StreamChunk(delta_type="text", text="ok")
        yield StreamChunk(delta_type="done", usage={"total_tokens": 3})


def test_runners_module_does_not_import_tui():
    """austere.app.runners must stay TUI-free so headless callers can use it.

    Uses a subprocess for isolation — `sys.modules` in the test process is
    polluted by other tests that legitimately load TUI modules, so we cannot
    observe runners' own import footprint here directly.
    """
    code = (
        "import sys; "
        "import austere.app.runners; "
        "leaked = sorted(m for m in sys.modules if m.startswith('austere.tui')); "
        "print(repr(leaked))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    leaked = eval(result.stdout.strip())
    assert leaked == [], f"app.runners transitively imported tui modules: {leaked}"


@pytest.mark.asyncio
async def test_run_react_v2_runs_headless():
    """A turn must complete end-to-end with no UI attached."""
    runtime = AgentRuntimeV2(
        llm_config={
            "provider": "chat_completions",
            "model_name": "test",
            "api_key": "not-needed",
            "base_url": "http://127.0.0.1/v1",
        },
        instructions=InstructionBundle(),
    )
    runtime.model_router = SingleModelRouter(_FinalOnlyLLM())
    runtime.executor = ToolExecutor(LocalToolProvider())

    run = await run_react_v2(
        runtime,
        "headless hello",
        interactions=DENY_USER_INTERACTION_PORT,
    )

    assert run.state.done is False
    assert run.state.current_node == "human"
    assert is_awaiting_human(run.state) is True
    assert [step.node_id for step in run.state.steps] == ["gate", "llm", "human"]


def test_import_austere_does_not_import_tui():
    code = (
        "import sys; "
        "import austere; "
        "leaked = sorted(m for m in sys.modules if m.startswith('austere.tui')); "
        "print(repr(leaked))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    assert eval(result.stdout.strip()) == []

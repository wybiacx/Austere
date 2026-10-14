"""Verify headless imports and execution without loading the TUI stack."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

import austere
from austere.app.interactions import DENY_USER_INTERACTION_PORT
from austere.app.runners import run_react_v2
from austere.app.runtime import AgentRuntimeV2
from austere.core.instructions import InstructionBundle
from austere.core.llm import SingleModelRouter, StreamChunk
from austere.core.runtime.human import is_awaiting_human
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider


def test_app_protocol_modules_stay_tui_free():
    """The four modules a non-terminal frontend imports must not pull in TUI.

    `session` / `events` / `interactions` / `views` are the whole platform
    contract; if any of them transitively imports `austere.tui`, a Web or GUI
    adapter inherits prompt_toolkit and Rich just by importing the protocol.
    Subprocess for the same reason as the runners test below.
    """
    code = (
        "import sys; "
        "import austere.app.session, austere.app.events, "
        "austere.app.interactions, austere.app.views; "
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
    assert leaked == [], f"app protocol modules transitively imported tui: {leaked}"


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


def test_import_austere_defers_provider_and_mcp_sdks():
    """Provider SDKs load with the selected adapter; MCP loads on connect."""
    code = (
        "import sys; "
        "import austere; "
        "loaded = sorted(m for m in ('anthropic', 'openai', 'mcp') if m in sys.modules); "
        "from austere.core.tools.providers import MCPToolProvider; "
        "print(repr((loaded, MCPToolProvider.__module__, 'mcp' in sys.modules)))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    loaded, provider_module, mcp_loaded = eval(result.stdout.strip())
    assert loaded == []
    assert provider_module == "austere.core.tools.providers.mcp"
    assert mcp_loaded


def test_host_depends_only_on_the_public_sdk():
    """austere.host is an adapter over austere.api; it must not reach into app/core internals."""
    host_dir = Path(austere.__file__).parent / "host"
    allowed_prefixes = ("austere.api", "austere.host")
    offenders: list[str] = []
    for path in sorted(host_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if name.split(".")[0] != "austere":
                    continue
                if name != "austere" and not name.startswith(allowed_prefixes):
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []

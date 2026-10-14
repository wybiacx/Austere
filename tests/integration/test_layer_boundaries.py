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
from austere.core.llm import SingleModelRouter
from austere.core.runtime.human import is_awaiting_human
from austere.core.tools.flow.executor import ToolExecutor
from austere.core.tools.providers.local import LocalToolProvider
from tests.helpers.runtime import FinalOnlyLLM


@pytest.mark.parametrize(
    "modules",
    [
        # The whole platform contract a non-terminal frontend imports: if any of
        # these pulls in `austere.tui`, a Web or GUI adapter inherits
        # prompt_toolkit and Rich just by importing the protocol.
        "austere.app.session, austere.app.events, austere.app.interactions, austere.app.views, austere.app.frontend",
        # Headless callers run turns through the runners.
        "austere.app.runners",
    ],
    ids=["app-protocol", "runners"],
)
def test_headless_app_modules_stay_tui_free(modules):
    # A subprocess isolates the import footprint: `sys.modules` in the test
    # process is polluted by other tests that legitimately load TUI modules.
    code = (
        "import sys; "
        f"import {modules}; "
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
    assert leaked == [], f"{modules} transitively imported tui: {leaked}"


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
    runtime.models.router = SingleModelRouter(FinalOnlyLLM())
    runtime.tooling.executor = ToolExecutor(LocalToolProvider())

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


_PACKAGE_ROOT = Path(austere.__file__).parent

# Layers each top-level package may import (besides itself). The direction is
# documented in doc/v2_architecture.md; tui reaches core names only through
# austere.app.frontend, and host is an adapter over the public SDK alone.
_ALLOWED_LAYERS = {
    "core": set(),
    "app": {"core", "logging"},
    "api": {"app", "core"},
    "tui": {"app"},
    "host": {"api"},
}
# Only the CLI constructs the terminal adapter.
_ALLOWED_FILE_EDGES = {("app/cli.py", "tui")}


def _imported_modules(path: Path):
    """Yield (lineno, absolute module) for every import, including deferred ones."""
    # The containing package of both `pkg/__init__.py` and `pkg/mod.py` is `pkg`.
    package = path.relative_to(_PACKAGE_ROOT.parent).parts[:-1]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                yield node.lineno, node.module
                continue
            base = package[: len(package) - (node.level - 1)]
            yield node.lineno, ".".join([*base, node.module] if node.module else base)


@pytest.mark.parametrize("layer", sorted(_ALLOWED_LAYERS))
def test_layer_imports_follow_dependency_direction(layer):
    allowed = _ALLOWED_LAYERS[layer] | {layer}
    offenders: list[str] = []
    for path in sorted((_PACKAGE_ROOT / layer).rglob("*.py")):
        relative = path.relative_to(_PACKAGE_ROOT).as_posix()
        for lineno, module in _imported_modules(path):
            parts = module.split(".")
            if parts[0] != "austere":
                continue
            target = parts[1] if len(parts) > 1 else "austere"
            if target in allowed or (relative, target) in _ALLOWED_FILE_EDGES:
                continue
            offenders.append(f"{relative}:{lineno} {module}")
    assert offenders == []

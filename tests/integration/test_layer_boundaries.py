"""Verify headless imports and execution without loading the TUI stack."""

from __future__ import annotations

import ast
import importlib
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
        "austere.app.session, austere.app.events, austere.app.interactions, austere.app.views, austere.app.replay, "
        "austere.app.frontend",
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


def _containing_package(relative: Path) -> tuple[str, ...]:
    # The containing package of both `pkg/__init__.py` and `pkg/mod.py` is `pkg`.
    return relative.parts[:-1]


def _from_import_module(node: ast.ImportFrom, package: tuple[str, ...]) -> str:
    """Absolute module of a `from ... import`, resolving relative levels."""
    if node.level == 0:
        return node.module
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, node.module] if node.module else base)


def _imported_modules(path: Path):
    """Yield (lineno, absolute module) for every import, including deferred ones."""
    package = _containing_package(path.relative_to(_PACKAGE_ROOT.parent))
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            yield node.lineno, _from_import_module(node, package)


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


def _python_files(*layers: str):
    for layer in layers:
        for path in sorted((_PACKAGE_ROOT / layer).rglob("*.py")):
            yield path.relative_to(_PACKAGE_ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_runtime_services_do_not_depend_on_the_facade():
    # Services receive explicit collaborators; only the facade module (and the
    # package re-export) may name AgentRuntimeV2, even for type annotations.
    offenders = [
        f"{relative}:{node.lineno}"
        for relative, tree in _python_files("app/runtime")
        if relative not in {"app/runtime/core.py", "app/runtime/__init__.py"}
        for node in ast.walk(tree)
        if isinstance(node, ast.Name | ast.alias)
        and (node.id if isinstance(node, ast.Name) else node.name) == "AgentRuntimeV2"
    ]
    assert offenders == []


def test_app_does_not_reach_into_other_objects_private_attributes():
    # State belongs to the object that owns it; other modules go through its
    # methods. Dunder names are protocol, not privacy.
    offenders = [
        f"{relative}:{node.lineno} {ast.unparse(node)}"
        for relative, tree in _python_files("app")
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr.startswith("_")
        and not node.attr.startswith("__")
        and not (isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"})
    ]
    assert offenders == []


_RUN_STATE_FIELDS = {"current_node", "done", "pending_tool_calls", "data", "iteration", "steps"}
_MUTATING_DICT_METHODS = {"pop", "popitem", "setdefault", "update", "clear"}
# The single module that owns the app's own RunState.data keys.
_RUN_STATE_KEY_OWNER = "app/runtime/run_keys.py"


def _is_run_state(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "state") or (
        isinstance(node, ast.Name) and node.id == "state"
    )


def _is_run_state_data(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "data" and _is_run_state(node.value)


def test_app_and_api_change_run_state_only_through_owning_helpers():
    # Core-defined fields and keys change through austere.core.runtime helpers;
    # app-defined keys only inside run_keys.py.
    offenders: list[str] = []
    for relative, tree in _python_files("app", "api"):
        if relative == _RUN_STATE_KEY_OWNER:
            continue
        for node in ast.walk(tree):
            targets: list[ast.AST] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, ast.AugAssign | ast.AnnAssign):
                targets = [node.target]
            elif isinstance(node, ast.Delete):
                targets = list(node.targets)
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr in _RUN_STATE_FIELDS
                    and _is_run_state(target.value)
                ) or (isinstance(target, ast.Subscript) and _is_run_state_data(target.value)):
                    offenders.append(f"{relative}:{node.lineno} {ast.unparse(target)}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _MUTATING_DICT_METHODS
                and _is_run_state_data(node.func.value)
            ):
                offenders.append(f"{relative}:{node.lineno} {ast.unparse(node.func)}")
    assert offenders == []


# Assembly modules pick concrete tool implementations and providers; they may
# import core leaf modules directly. Keep this list short. The SDK (api) has
# no assembly module: it only consumes core through package entries.
_CORE_LEAF_IMPORTERS = {
    "app/cli.py",
    "app/factory.py",
    "app/runtime/core.py",
    "app/runtime/models.py",
    "app/runtime/tooling.py",
}


def _is_core_package(module: str) -> bool:
    return (_PACKAGE_ROOT.parent.joinpath(*module.split(".")) / "__init__.py").is_file()


def test_app_and_api_import_core_only_through_package_entries():
    # A core package's __init__ (and its __all__) is the surface the upper
    # layers may depend on; leaf modules stay free to move inside core.
    offenders = [
        f"{relative}:{lineno} {module}"
        for layer in ("app", "api")
        for path in sorted((_PACKAGE_ROOT / layer).rglob("*.py"))
        if (relative := path.relative_to(_PACKAGE_ROOT).as_posix()) not in _CORE_LEAF_IMPORTERS
        for lineno, module in _imported_modules(path)
        if module.startswith("austere.core.") and not _is_core_package(module)
    ]
    assert offenders == []


def _undeclared_core_names(tree: ast.AST, package: tuple[str, ...]) -> list[str]:
    """`lineno module.name` for each name imported from a core package entry
    but missing from that entry's __all__ (relative imports resolved)."""
    undeclared: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = _from_import_module(node, package)
        if not (module == "austere.core" or module.startswith("austere.core.")) or not _is_core_package(module):
            continue
        declared = set(getattr(importlib.import_module(module), "__all__", ()))
        undeclared.extend(f"{node.lineno} {module}.{alias.name}" for alias in node.names if alias.name not in declared)
    return undeclared


def test_app_and_api_import_only_names_declared_by_core_package_entries():
    # `from <core package> import <leaf module>` would bypass the path check
    # above. Only names in the entry's __all__ count as its surface; a
    # submodule is importable as a namespace once the entry declares it.
    offenders = [
        f"{relative}:{entry}"
        for relative, tree in _python_files("app", "api")
        if relative not in _CORE_LEAF_IMPORTERS
        for entry in _undeclared_core_names(tree, ("austere", *_containing_package(Path(relative))))
    ]
    assert offenders == []


def test_undeclared_core_name_check_resolves_relative_imports():
    tree = ast.parse(
        "from ..core.runtime import event\n"
        "from ..core import runtime\n"
        "from ..core.runtime import Run\n"
        "from austere.core.runtime import step\n"
    )

    assert _undeclared_core_names(tree, ("austere", "app")) == [
        "1 austere.core.runtime.event",
        "2 austere.core.runtime",
        "4 austere.core.runtime.step",
    ]

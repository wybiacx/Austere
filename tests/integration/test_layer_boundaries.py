"""Structural witnesses for the app↔tui layering contract.

Both directions are pinned here. Downward: the app-layer protocol modules
(`runners`, plus the `session`/`events`/`interactions`/`views` quartet a
non-terminal frontend imports) must stay TUI-free, so a headless or Web caller
does not inherit a terminal stack. Upward: every TUI module that consumes
app-layer data must go through typed events and view models, never a live
runtime, history, provider, or persistence object. If anyone reaches across
either direction, one of these tests fails.
"""

from __future__ import annotations

import ast
import io
import subprocess
import sys
import tokenize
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


# Every TUI module that consumes app-layer data. The rule is the same for all
# of them: typed events and view models only — no live runtime, history,
# provider, or persistence objects. renderer.py was split into screens/ and
# tool_renderers.py into tools/ + blocks/; events.py into stream/ and
# adapter.py's rendering into live/ + controls/. The implementation
# files of those packages are COLLECTED, not enumerated — renderers/ is a
# directory that grows a file per domain, and a hand-written list would
# silently skip every new one. Facade `__init__.py`s only re-export
# (invariant 14) and are excluded; adapter/approval/rollback stay top-level
# modules.
_TUI_CONSUMER_PACKAGES = (
    "austere/tui/screens",
    "austere/tui/blocks",
    "austere/tui/tools",
    "austere/tui/stream",
    "austere/tui/live",
    "austere/tui/controls",
    "austere/tui/transcript",
)


def _tui_consumer_modules() -> tuple[str, ...]:
    modules = [
        "austere/tui/adapter.py",
        "austere/tui/session.py",
        "austere/tui/approval.py",
        "austere/tui/rollback.py",
        "austere/tui/selection.py",
    ]
    for package in _TUI_CONSUMER_PACKAGES:
        found = sorted((REPO_ROOT / package).rglob("*.py"))
        implementation = [path for path in found if path.name != "__init__.py"]
        # A renamed or deleted package must fail HERE: rglob on a missing
        # directory silently yields nothing, and an empty contribution would
        # drop a whole package from the scan without a red test.
        if not implementation:
            raise AssertionError(f"no implementation files under {package} — package moved?")
        modules.extend(str(path.relative_to(REPO_ROOT)) for path in implementation)
    return tuple(modules)


_TUI_CONSUMER_MODULES = _tui_consumer_modules()

_FORBIDDEN_TUI_TOKENS = (
    "runtime.",
    "history.items",
    "list_saved_runs",
    "executor.provider",
    "HistoryItemKind",
    "HistoryStore",
    "Run)",
)


def _executable_source(source: str) -> str:
    """Source with imports, comments, and string literals blanked out.

    This test must fail on code that reaches through a layer, never on prose
    that merely mentions one — otherwise the fix for a red run is to reword a
    comment, and the witness stops meaning anything. Three things are not
    reach-through: imports are declarations (`from austere.core.runtime.event
    import ...` is the legitimate event contract, and parenthesized blocks
    continue onto lines that no prefix check would catch), comments are
    documentation, and string literals are display text.

    Blanked in place rather than filtered out: joining surviving tokens would
    split `session.runtime.policy` apart and the scan would miss the very
    thing it exists to catch.
    """
    lines = source.splitlines()
    spans: list[tuple[int, int, int, int]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            end = node.end_lineno or node.lineno
            spans.append((node.lineno, 0, end, len(lines[end - 1])))
    # FSTRING_MIDDLE is the literal text of an f-string; its interpolations are
    # ordinary NAME/OP tokens and stay scannable.
    literal_types = {tokenize.COMMENT, tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in literal_types:
            spans.append((*token.start, *token.end))

    grid = [list(line) for line in lines]
    for start_row, start_col, end_row, end_col in spans:
        for row in range(start_row, end_row + 1):
            cells = grid[row - 1]
            first = start_col if row == start_row else 0
            last = end_col if row == end_row else len(cells)
            for column in range(first, min(last, len(cells))):
                cells[column] = " "
    return "\n".join("".join(cells) for cells in grid)


@pytest.mark.parametrize("module_path", _TUI_CONSUMER_MODULES)
def test_tui_does_not_reach_into_runtime_or_history_objects(module_path):
    body = _executable_source((REPO_ROOT / module_path).read_text(encoding="utf-8"))

    assert [token for token in _FORBIDDEN_TUI_TOKENS if token in body] == []


def test_tui_reach_through_scan_reads_code_not_prose():
    """The scan's own witness: real access caught, prose and imports ignored.

    Without this, a future "simplification" of `_executable_source` could
    silently reduce the scan to nothing and every module above would still
    pass.
    """
    caught = _executable_source("def f(self):\n    return self.session.runtime.policy.auto_approve\n")
    assert "runtime." in caught

    ignored = _executable_source(
        "from austere.core.runtime.event import Event\n"
        "from austere.app.views import (\n"
        "    HistoryStore,\n"
        ")\n"
        "# explains why we never touch runtime.history here\n"
        'NOTE = "history.items is off limits"\n'
    )
    assert [token for token in _FORBIDDEN_TUI_TOKENS if token in ignored] == []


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

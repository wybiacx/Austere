"""TUI 渲染快照基线设施（`doc/tui_unification.md` 阶段 1）。

facade：场景注册（registry）、钉扎环境与执行（harness）、CLI（__main__）。
快照是可再生产物、不入库；用法见 ``python -m tests.helpers.tui_snapshot -h``。
"""

from __future__ import annotations

from tests.helpers.tui_snapshot.harness import (
    FIXED_MONOTONIC,
    FIXED_TIME,
    SizedDummyOutput,
    fragments_plain_text,
    pinned_tui_environment,
    render_app_grid,
    run_all,
    run_scenario,
    serialize_fragments,
)
from tests.helpers.tui_snapshot.registry import SCENARIOS, Scenario, all_scenarios, register, scenario

__all__ = [
    "FIXED_MONOTONIC",
    "FIXED_TIME",
    "SCENARIOS",
    "Scenario",
    "SizedDummyOutput",
    "all_scenarios",
    "fragments_plain_text",
    "pinned_tui_environment",
    "register",
    "render_app_grid",
    "run_all",
    "run_scenario",
    "scenario",
    "serialize_fragments",
]

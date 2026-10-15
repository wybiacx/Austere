"""Tool renderer registry — the core extension point for v2 TUI.

加新工具或自定义现有工具渲染：写一个 `ToolRenderer` 子类并 `register()`，
不需要改 events.py。

包门面只做再导出与注册触发：import 各 renderer 模块使其模块尾部的
`register(...)` 在导入期填充注册表——漏 import 一个模块即缺一批注册名，
由 `tests/tui/test_snapshot_facility.py` 的 fixtures/注册表相等断言守住。
门面只导出公开 API：需要注册表本身或某个 renderer 的
内部常量的测试，从属主模块（`tools.registry` / `tools.renderers.*`）直接取。
"""

from austere.tui.tools import renderers  # noqa: F401  (子包命名空间)
from austere.tui.tools.base import (
    ToolRenderContext,
    ToolRenderer,
    strip_exit_code,
)
from austere.tui.tools.registry import (
    get_renderer,
    register,
)
from austere.tui.tools.renderers import (  # noqa: F401  (导入即注册)
    execution,
    filesystem,
    git,
    interaction,
    plan,
    reminder,
    subagent,
    utility,
    web,
)
from austere.tui.tools.renderers.reminder import render_reminder_notice
from austere.tui.tools.renderers.subagent import (
    is_explore_background_spawn,
    render_explore_spawn_batch,
    render_subagent_notice,
    render_subagent_notice_details,
    subagent_cost_summary,
)
from austere.tui.tools.renderers.web import url_domain

__all__ = [
    "ToolRenderContext",
    "ToolRenderer",
    "get_renderer",
    "is_explore_background_spawn",
    "register",
    "render_explore_spawn_batch",
    "render_reminder_notice",
    "render_subagent_notice",
    "render_subagent_notice_details",
    "strip_exit_code",
    "subagent_cost_summary",
    "url_domain",
]

"""Tool renderer registry — the core extension point for v2 TUI.

加新工具或自定义现有工具渲染：写一个 `ToolRenderer` 子类并 `register()`，
不需要改 events.py。

包门面只做再导出与注册触发：import 各 renderer 模块使其模块尾部的
`register(...)` 在导入期填充 `_REGISTRY`——漏 import 一个模块即缺一批注册名，
由 `tests/tui/test_snapshot_facility.py` 的 fixtures/_REGISTRY 相等断言守住。
下划线名的再导出是测试/快照/adapter 的既有契约，阶段 9 私有名提升时收敛。
"""

from austere.tui.tools import renderers  # noqa: F401  (子包命名空间)
from austere.tui.tools.base import (
    ToolRenderContext,
    ToolRenderer,
)
from austere.tui.tools.base import (
    _compact_text as _compact_text,
)
from austere.tui.tools.base import (
    _strip_exit_code as _strip_exit_code,
)
from austere.tui.tools.registry import (
    _REGISTRY as _REGISTRY,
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
    subagent,
    utility,
    web,
)
from austere.tui.tools.renderers.subagent import (
    _EXPLORE_RESULT_PREVIEW_LINES as _EXPLORE_RESULT_PREVIEW_LINES,
)
from austere.tui.tools.renderers.subagent import (
    is_explore_background_spawn,
    render_explore_spawn_batch,
    render_subagent_notice,
    subagent_cost_summary,
)

__all__ = [
    "ToolRenderContext",
    "ToolRenderer",
    "get_renderer",
    "is_explore_background_spawn",
    "register",
    "render_explore_spawn_batch",
    "render_subagent_notice",
    "subagent_cost_summary",
]

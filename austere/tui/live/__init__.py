"""live region 渲染（层 ⑤，自 `adapter.py` 下沉）。

输入框上方那块随时间重画的区域，以及输入框下面那条常驻状态栏。全部渲染函数
都只吃一个视图结构体加时间，不认识会话、注册表或控制器：

- `view` ── 每帧的输入结构体（adapter 装配，live 只读）
- `region` ── 行序装配与惰性空行协议
- `animation` ── spinner / shimmer / pulse
- `head` ── 工具尾巴的头行
- `tool_tail` ── 运行中工具的实时尾巴
- `overlays` ── 只读批次 / web 活动浮层
- `panels` ── 后台分组面板的视图、任务面板行
- `status` ── 状态栏与 context 量表

包门面只做再导出（不变量 14）。包内模块之间走具体模块路径，不经本文件。
"""

from austere.tui.live.panels import background_panel_view, shell_detail_view, subagent_detail_view, task_panel_rows
from austere.tui.live.region import exec_region
from austere.tui.live.status import coerce_nonnegative_int, status_row
from austere.tui.live.view import LiveRegionView, StatusRowView

__all__ = [
    "LiveRegionView",
    "StatusRowView",
    "background_panel_view",
    "coerce_nonnegative_int",
    "exec_region",
    "shell_detail_view",
    "status_row",
    "subagent_detail_view",
    "task_panel_rows",
]

"""live region 与状态栏每帧的输入结构体。

`TerminalAdapter` 每帧装配一次，`live/` 只读——渲染函数因此是纯函数，可以单独
喂数据测试，也不必知道会话、注册表或控制器长什么样。

刻意只装「一帧要画什么」：`DisplayManager` 与 `Console` 是全层可用的单例服务
（阶段 9 已登记这条事实），渲染侧直接取用，不塞进结构体。

同一帧内的 provider 快照取一次：芯片与它的面板本来就各自取样、相差一帧内的计数
（`TerminalAdapter._background_chips` 的注释），一帧里统一成一次读取只会更自洽。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from austere.app.views import ContextStatusView, ShellTaskRow, SubagentPanelRow, TaskPanelRow
from austere.tui.controls import PanelNavState


@dataclass(frozen=True)
class LiveRegionView:
    """输入框上方那块 live region 的一帧。"""

    turn_active: bool
    turn_elapsed: float
    panel: PanelNavState
    shell_rows: tuple[ShellTaskRow, ...] = ()
    subagent_rows: tuple[SubagentPanelRow, ...] = ()
    task_panel: tuple[TaskPanelRow, ...] = ()


@dataclass(frozen=True)
class StatusRowView:
    """常驻状态栏的一帧。"""

    approval: str
    model: str
    reasoning: str
    plan_active: bool
    panel: PanelNavState
    context: ContextStatusView
    # `(group key, running count)`，按行内顺序；空 = 没有后台工作。
    chips: tuple[tuple[str, int], ...] = field(default_factory=tuple)

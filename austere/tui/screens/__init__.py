"""Static screens for v2 REPL: banner, help, slash command views.

包门面只做再导出（不变量 14），且只导出公开 API——需要内部符号的测试从属主
模块直接 import（阶段 9 私有名提升）。

事件回放的驱动不在本包：它归 `austere/tui/replay.py`，本包只提供回放条目的
块打印器（`print_memory_replay` 与 `print_replayed_*`）。
"""

from austere.tui.screens.banner import print_banner, print_help
from austere.tui.screens.listings import (
    print_messages,
    print_runs,
    print_stats,
    print_summary,
    print_tools,
)
from austere.tui.screens.notices import (
    print_blank,
    print_error,
    print_info,
    print_wake_notice,
)
from austere.tui.screens.replay import (
    print_memory_replay,
    print_replayed_approved_plan,
    print_replayed_eviction,
    print_replayed_summary,
    print_replayed_user_prompt,
    print_user_message,
)

__all__ = [
    "print_banner",
    "print_blank",
    "print_error",
    "print_help",
    "print_info",
    "print_memory_replay",
    "print_messages",
    "print_replayed_approved_plan",
    "print_replayed_eviction",
    "print_replayed_summary",
    "print_replayed_user_prompt",
    "print_runs",
    "print_stats",
    "print_summary",
    "print_tools",
    "print_user_message",
    "print_wake_notice",
]

"""事件 → 块的编排（层 ④，原 `austere/tui/events.py`）。

包门面只做再导出（不变量 14），且只导出公开 API——需要内部符号的测试从属主
模块直接 import。分发表与 `on_event_v2` 入口住 `dispatch.py` 而不是本文件：
门面里不放实现。

模块划分（一个文件一个被读取的理由）：

- `state` ── 跨事件携带的状态与它唯一的持有者
- `commit` ── 块进 scrollback 的唯一出口
- `call_blocks` ── held call block 与两个抑制集
- `tool_events` ── 工具生命周期 handler
- `read_batch` ── 只读批次折叠与 2b 摘要
- `tool_output` ── 工具实时输出窗口
- `paths` ── 展示路径缩短
- `notifications` ── 后台 / 子代理 / kill 通知气泡
- `turn` ── turn 完成标记
- `dispatch` ── 分发入口、流式与节点/运行生命周期 handler
- `replay` ── 回放编排
"""

from austere.tui.stream.call_blocks import (
    discard_deferred_tool_call,
    flush_deferred_tool_call,
    hold_deferred_call_note,
    hold_execution_call,
    record_read_only_approval,
    suppress_next_denied_trace,
    suppress_next_write_result_detail,
)
from austere.tui.stream.commit import print_tool_renderable
from austere.tui.stream.dispatch import (
    commit_pending_tool_blocks,
    flush_event_stream_v2,
    on_event_v2,
    reset_event_stream_v2,
)
from austere.tui.stream.read_batch import format_subagent_action, is_read_only_batch_tool, refresh_read_batch_history
from austere.tui.stream.replay import print_run_replay
from austere.tui.stream.retained import refresh_retained_tools
from austere.tui.stream.state import EventStreamState, get_event_stream_state
from austere.tui.stream.turn import done_word_key, print_turn_finished

__all__ = [
    "EventStreamState",
    "commit_pending_tool_blocks",
    "discard_deferred_tool_call",
    "flush_deferred_tool_call",
    "flush_event_stream_v2",
    "format_subagent_action",
    "get_event_stream_state",
    "hold_deferred_call_note",
    "hold_execution_call",
    "is_read_only_batch_tool",
    "record_read_only_approval",
    "on_event_v2",
    "print_run_replay",
    "print_tool_renderable",
    "print_turn_finished",
    "done_word_key",
    "reset_event_stream_v2",
    "refresh_read_batch_history",
    "refresh_retained_tools",
    "suppress_next_denied_trace",
    "suppress_next_write_result_detail",
]

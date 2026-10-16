"""事件流跨事件携带的状态：批次、held call block、抑制集、输出窗口。

8 个模块级可变全局先收进 `EventStreamState`，`events.py` 才敢拆成本包——反过来
做只会把进程级全局变成跨模块全局：读写点从一个文件散到十几个，且包内任一模块
import 另一模块时全局的初始化顺序开始有意义。本模块是这个包里唯一允许持有可变
模块级状态的地方（`tests/tui/test_tui_structure.py` 扫整个包守住这条）。

两个记录体保持私有：它们是本包的内部契约（同目录兄弟模块互读放行），不进包门面
——公开它们等于让跨包消费者绕过结构守卫的边界检查。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from rich.text import Text

from austere.tui.layout.ansi import OutputDecoder
from austere.tui.tools import ToolRenderContext

if TYPE_CHECKING:
    from austere.tui.transcript.model import TranscriptStore


@dataclass
class _ReviewedWrite:
    context: ToolRenderContext
    store: TranscriptStore
    block_id: int


@dataclass
class _ReadOnlyToolCall:
    name: str
    arguments: dict[str, Any]
    display_arguments: dict[str, Any]
    status: str = "started"
    approval_requested: bool = False
    # An image read's display metadata (format, size): counted apart from files
    # in the summary and named in the expanded row.
    image: dict[str, Any] | None = None


@dataclass
class _RetainedTool:
    block_id: int
    context: ToolRenderContext
    started: float
    label: str = ""
    lines: tuple[str, ...] = ()
    tool_calls: int = 0
    pending: bool = False
    detail_lines: tuple[str, ...] = ()
    styled_lines: tuple[Text, ...] | None = None
    styled_detail_lines: tuple[Text, ...] | None = None


@dataclass
class _ToolOutputWindow:
    name: str
    # Completed lines, without the stream they came from: stdout and stderr
    # render identically (D1), so the tag has no consumer past assembly.
    lines: list[str]
    omitted: int = 0
    # The stream of the still-unterminated tail. Load-bearing during assembly:
    # a chunk continues `pending_text` only when it comes from the SAME stream,
    # otherwise the pending line is closed first.
    pending_stream: str = "stdout"
    pending_text: str = ""
    styled_lines: list[Text] = field(default_factory=list)
    pending_styled: Text = field(default_factory=Text)
    decoders: dict[str, OutputDecoder] = field(default_factory=dict)
    # The running command, sourced from the held call block at first delta so
    # the live toolbar tail can show what is executing.
    command: str = ""
    # Head-line context from the same held block (bash: the explanation).
    head_suffix: str = ""
    # Tool calls seen in this tool's own output, counted at append time and
    # never decremented — the line buffer drops old lines, the tally must not.
    tool_calls: int = 0


@dataclass
class EventStreamState:
    """Everything the dispatcher carries BETWEEN events: batches, held call
    block, suppression sets, output windows.

    An object rather than a set of module-level globals, so that this package's
    modules all read and write ONE holder instead of each keeping its own. The
    single holder below is this module's, in the same shape as ``get_console()``
    / ``get_display()``.
    """

    # Read-only calls folded into the one-line "2b" summary (see
    # read_batch.flush_read_only_batch).
    read_only_batch: list[_ReadOnlyToolCall] = field(default_factory=list)
    read_batch_block_id: int | None = None
    read_batch_started: float = 0.0
    retained_tools: dict[int, _RetainedTool] = field(default_factory=dict)
    reviewed_writes: list[_ReviewedWrite] = field(default_factory=list)
    # Background explore spawns held for the fold; sealed by the next event that
    # is not one of theirs (see dispatch.on_event_v2 / tool_events).
    explore_spawn_batch: list[ToolRenderContext] = field(default_factory=list)
    # Call block held between TOOL_CALL_STARTED and the authorization outcome,
    # plus the decision note attached while a write tool runs to completion.
    deferred_call_block: ToolRenderContext | None = None
    deferred_call_note: Text | None = None
    suppressed_denied_traces: set[str] = field(default_factory=set)
    # A loud safety verdict (dangerous / uncertain / unavailable) per call,
    # held from SAFETY_REVIEWED until the approval decision records it. Live,
    # the approval panel takes it; a replay has no panel, so the call's own
    # outcome event records it instead (stream/approval_record.py).
    pending_safety_verdicts: dict[str, str] = field(default_factory=dict)
    tool_output_windows: dict[str, _ToolOutputWindow] = field(default_factory=dict)
    suppressed_write_result_details: set[str] = field(default_factory=set)
    # Rotation memory for the turn-done word. Deliberately NOT cleared by
    # reset_turn(): its whole job is to avoid repeating the previous marker's
    # word, and turn boundaries are exactly what it has to reach across.
    last_done_word: str | None = None

    def reset_turn(self) -> None:
        """Drop what a turn boundary invalidates (see reset_event_stream_v2)."""
        self.read_only_batch.clear()
        self.read_batch_block_id = None
        self.read_batch_started = 0.0
        self.retained_tools.clear()
        self.reviewed_writes.clear()
        self.explore_spawn_batch.clear()
        self.tool_output_windows.clear()
        self.suppressed_write_result_details.clear()
        self.deferred_call_block = None
        self.deferred_call_note = None
        self.suppressed_denied_traces.clear()
        self.pending_safety_verdicts.clear()


_STATE = EventStreamState()


def get_event_stream_state() -> EventStreamState:
    """The event stream's state, owned by this module for the whole session."""
    return _STATE

"""v2 layout primitives — left-rule + indent grammar, no boxed panels.

所有 events / tool renderer 通过这里取布局原语，禁止在调用方手画 `╭─` `▎` 等。
包门面只做再导出（不变量 14）。`text.py` 持截断与分隔符的单一实现（阶段 3A）；
其大小写槽位留空——T5 未被本阶段认领，去向见台账 T5 行注。

下划线名（`_TOOL_DISPLAY_NAMES`、`_READ_ONLY_TALLY_TENSE`）的再导出是测试与
快照对照表的既有契约，阶段 9 做私有名提升时一并收敛。
"""

from austere.tui.layout.counting import (
    _READ_ONLY_TALLY_TENSE as _READ_ONLY_TALLY_TENSE,
)
from austere.tui.layout.counting import (
    READ_BATCH_RECENT_OPS,
    format_duration,
    format_turn_duration,
    omitted_earlier_note,
    omitted_more_note,
    read_only_tally_noun,
    read_only_tally_verb,
)
from austere.tui.layout.naming import (
    _TOOL_DISPLAY_NAMES as _TOOL_DISPLAY_NAMES,
)
from austere.tui.layout.naming import (
    display_tool_name,
    info_line,
    status_line,
)
from austere.tui.layout.rules import (
    branch_body_options,
    branch_ruled,
    key_value_lines,
    labeled_block,
    left_ruled,
    section_rule,
)
from austere.tui.layout.text import (
    ELLIPSIS,
    LABEL_SEP,
    compact,
    truncate,
)

__all__ = [
    "ELLIPSIS",
    "LABEL_SEP",
    "READ_BATCH_RECENT_OPS",
    "branch_body_options",
    "branch_ruled",
    "compact",
    "display_tool_name",
    "format_duration",
    "format_turn_duration",
    "info_line",
    "key_value_lines",
    "labeled_block",
    "left_ruled",
    "omitted_earlier_note",
    "omitted_more_note",
    "read_only_tally_noun",
    "read_only_tally_verb",
    "section_rule",
    "status_line",
    "truncate",
]

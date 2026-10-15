"""v2 layout primitives — left-rule + indent grammar, no boxed panels.

所有 events / tool renderer 通过这里取布局原语，禁止在调用方手画 `╭─` `▎` 等。
「不加框」管的是 transcript 与工具渲染；停靠交互面板的圆角边框只由
`controls/frame.py` 绘制（D47），两者以「事件流 vs 交互面板」为界。
包门面只做再导出（不变量 14），且只导出公开 API——需要内部符号（数据表等）的
测试从属主模块直接 import。`text.py` 持截断、分隔符与词轮换的单一实现，
`counting.py` 持计数短语与时长的单一实现——复数与时态的词形不在这里，它们是
`austere/tui/messages` 的数据；其大小写槽位留空，理由见 `text.py` 的 docstring。
"""

from austere.tui.layout.counting import (
    READ_BATCH_RECENT_OPS,
    count_phrase,
    format_byte_size,
    format_duration,
    format_turn_duration,
    omitted_earlier_note,
    omitted_more_note,
    read_only_tally_noun_key,
    read_only_tally_verb,
)
from austere.tui.layout.naming import (
    display_tool_name,
    info_line,
    status_line,
)
from austere.tui.layout.paths import (
    absolute_display_path,
    display_path,
    display_path_arguments,
    set_display_workspace_root,
)
from austere.tui.layout.rules import (
    branch_body_options,
    branch_ruled,
    key_value_lines,
    left_ruled,
    section_rule,
)
from austere.tui.layout.text import (
    ELLIPSIS,
    LABEL_SEP,
    compact,
    pack_label_rows,
    rotate_word,
    truncate,
)

__all__ = [
    "ELLIPSIS",
    "LABEL_SEP",
    "READ_BATCH_RECENT_OPS",
    "absolute_display_path",
    "branch_body_options",
    "branch_ruled",
    "compact",
    "count_phrase",
    "display_path",
    "display_path_arguments",
    "display_tool_name",
    "format_byte_size",
    "format_duration",
    "format_turn_duration",
    "info_line",
    "key_value_lines",
    "left_ruled",
    "omitted_earlier_note",
    "omitted_more_note",
    "pack_label_rows",
    "read_only_tally_noun_key",
    "read_only_tally_verb",
    "rotate_word",
    "section_rule",
    "set_display_workspace_root",
    "status_line",
    "truncate",
]

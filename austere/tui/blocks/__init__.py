"""块语法原语的包门面：clamp / diff / lang / result。

全部符号是公开 API（阶段 9 私有名提升）：消费方是 tools 域、screens、事件流
与 adapter，跨模块使用的名字不再带下划线。
"""

from austere.tui.blocks.clamp import ClampedCommand, ClampedOutput, ClampedRenderable
from austere.tui.blocks.diff import render_review_diff
from austere.tui.blocks.lang import guess_lang
from austere.tui.blocks.result import (
    block,
    branch_row,
    branch_row_body_options,
    capped_code,
    labeled_block,
    result_block,
)

__all__ = [
    "ClampedCommand",
    "ClampedOutput",
    "ClampedRenderable",
    "block",
    "branch_row",
    "branch_row_body_options",
    "capped_code",
    "guess_lang",
    "labeled_block",
    "render_review_diff",
    "result_block",
]

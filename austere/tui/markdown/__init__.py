"""markdown 渲染族的包门面：文档元素覆盖、CJK 换行、流式切分。

只做再导出，不放实现（台账不变量 14）。调用方一律从包根 import。
"""

from austere.tui.markdown.document import CompactMarkdown
from austere.tui.markdown.stream import (
    is_structural_block,
    split_committable_markdown,
    split_markdown_blocks,
)
from austere.tui.markdown.wrap import CJKText

__all__ = [
    "CJKText",
    "CompactMarkdown",
    "is_structural_block",
    "split_committable_markdown",
    "split_markdown_blocks",
]

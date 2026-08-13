"""markdown 族 — CompactMarkdown 主题闭合现状与流式分块。

阶段 6（markdown 主题）与阶段 3（截断/换行）的验收对照面：h1–h6 现状同貌、
斜体与正文无差异、删除线走 rich 默认等，都如实入快照。
"""

from __future__ import annotations

from austere.tui.console import get_console
from austere.tui.display import get_display
from austere.tui.markdown import CompactMarkdown
from tests.helpers.tui_snapshot.registry import scenario

_HEADINGS = "\n\n".join(f"{'#' * level} 标题层级 h{level}" for level in range(1, 7))

_EMPHASIS = (
    "正文基线。*斜体一段*，**加粗一段**，~~删除线一段~~，`行内代码`，"
    "[链接文字](https://example.com)。\n\n"
    "> 引用块一行。\n\n---\n\n引用与分隔线之后的收尾段。"
)

_CODE_AND_LISTS = (
    '```python\ndef main() -> int:\n    print("hello")\n    return 0\n```\n\n'
    "- 第一项\n- 第二项\n  - 嵌套项\n\n1. 有序一\n2. 有序二\n\n"
    "| 列 A | 列 B |\n|---|---|\n| 1 | 甲 |\n| 2 | 乙 |"
)


@scenario("headings-h1-h6", "markdown", covers=("sheet:markdown-headings",))
def _headings():
    get_console().print(CompactMarkdown(_HEADINGS))


@scenario("emphasis-and-links", "markdown", covers=("sheet:markdown-emphasis",))
def _emphasis():
    get_console().print(CompactMarkdown(_EMPHASIS))


@scenario("code-lists-table", "markdown")
def _code_lists_table():
    get_console().print(CompactMarkdown(_CODE_AND_LISTS))


@scenario("cjk-wrap-narrow-24", "markdown", width=24)
def _cjk_wrap_narrow():
    get_console().print(CompactMarkdown("中文宽字符按 cell 计数换行，混入 English words 时也不在半个字符处断开。"))


_STREAM_SOURCE = (
    "# 阶段结论\n\n第一段说明，包含 `行内代码`。\n\n- 列表项 A\n- 列表项 B\n\n```python\nprint('hi')\n```\n\n收尾段落。"
)


@scenario("stream-chunk-step3", "markdown")
def _stream_chunk_step3():
    display = get_display()
    for index in range(0, len(_STREAM_SOURCE), 3):
        display.feed_markdown(_STREAM_SOURCE[index : index + 3])
        display.flush_deferred_markdown(force=True)
    display.hide()


@scenario("stream-chunk-whole", "markdown")
def _stream_chunk_whole():
    display = get_display()
    display.feed_markdown(_STREAM_SOURCE)
    display.flush_deferred_markdown(force=True)
    display.hide()

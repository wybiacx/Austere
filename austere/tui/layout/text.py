"""文本原语：截断与标签分隔符的单一实现（doc/tui_unification.md 阶段 3）。

- 截断按终端 cell 计数（CJK 在正确的位置截断），截断标记取
  `GLYPHS["ellipsis"]`——省略号只在 token 层定义一次。
- `LABEL_SEP` 是「带空格标签分隔符」的唯一派生点：token 存裸 `·`，
  渲染层一律取这里的成品，不再各自拼 `f" {GLYPHS['label_sep']} "`。
- `locale` 形参是 i18n 接口预留（阶段 9C 定来源与解析），当前不参与分支。
- `rotate_word` 是「轮换一个装饰词、避开上一次」的单一实现（D8 裁决保留轮换，
  两份实现的统一归阶段 9）。它落在原语层而不是任一消费方，因为 events 的完成词
  与 display 的流式状态词分属两层且互不可见；9C 把词表搬进 `messages/` 时，
  规则留在这里（目录存值、代码存规则）。

大小写原语的槽位有意留空：T5 未被本阶段认领（见台账 T5 行的去向注）。
"""

from __future__ import annotations

import random
from collections.abc import Sequence

from rich.cells import cell_len

from austere.tui.theme import GLYPHS

ELLIPSIS = GLYPHS["ellipsis"]
LABEL_SEP = f" {GLYPHS['label_sep']} "


def compact(text: str, limit: int = 120, *, locale: str | None = None) -> str:
    """折叠空白后按 cell 截断：单行摘要（工具头、shimmer 标签、任务简述）用。

    与 `truncate` 的分工：`truncate` 假定调用方已控制换行，`compact` 负责把
    任意多行文本压成一行再截。
    """
    return truncate(" ".join((text or "").split()), limit, locale=locale)


def truncate(text: str, width: int, *, locale: str | None = None) -> str:
    """Truncate to `width` display cells, marking the cut with a trailing ….

    Rendering surfaces that cannot wrap (the exec region's Window renders with
    wrap_lines=False, single-line heads and labels elsewhere) cut an over-long
    row at the terminal edge leaving no sign anything was dropped; clipping
    through here keeps the cut visible. Measured in cells, not characters, so
    CJK text clips at the right place.
    """
    del locale  # i18n 预留：省略字符与截断位按 locale 分支时启用。
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    budget = width - 1  # room for the ellipsis
    used = 0
    kept: list[str] = []
    for char in text:
        cell = cell_len(char)
        if used + cell > budget:
            break
        used += cell
        kept.append(char)
    return "".join(kept) + ELLIPSIS


def rotate_word(words: Sequence[str], current: str | None = None) -> str:
    """Pick a word from `words` at random, avoiding an immediate repeat.

    Callers keep their own "what was shown last" memory (the stream state's
    `last_done_word`, the display manager's `_stream_status_word`) and pass it
    in — the rule is shared, the memory is not. Falls back to the full list when
    it holds nothing but `current`, so a one-word vocabulary still returns it
    instead of raising.
    """
    return random.choice([word for word in words if word != current] or list(words))

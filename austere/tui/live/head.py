"""live region 的头行原语。

`_live_head` 是运行中工具尾巴的头行；`_tool_count_segments` 另由展开的后台
subagent 分组（`live/panels.py`）复用——两处的运行中工具数必须用同一种措辞。
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.cells import cell_len

from austere.tui.layout import LABEL_SEP, count_phrase, truncate


def _live_head(name: str, label: str, trailing: Sequence[str], avail: int) -> str:
    """`<Name> · <label> · <trailing…>`, clipped to `avail` display cells.

    The trailing segments — the clock, the tool count, the `output` filler — are
    short and are the point of the head, so they are RESERVED: an over-long
    `label` is what gives way. Clipping the joined string from the right instead
    would drop the clock exactly when the head is crowded, and the label is
    always model-authored prose of no bounded length (a bash explanation, a
    subagent's task summary).
    """
    sep = LABEL_SEP
    head = sep.join([name, *trailing])
    if label:
        # 预算与裁剪同尺：room 按 rich cell_len 计，与 truncate 的度量一致——
        # 两库混用时依赖升级可能差出一个 cell。
        room = avail - cell_len(head) - cell_len(sep)
        # Newlines collapse: one line.
        clipped = truncate(" ".join(label.split()), room) if room > 0 else ""
        if clipped:
            head = sep.join([name, clipped, *trailing])
    # Backstop for a terminal too narrow for even the name and the trailing bits.
    return truncate(head, avail)


def _tool_count_segments(count: int) -> list[str]:
    """The running `N tools` head segment, or nothing at 0.

    The live tail (sync explore, counted off its output stream) and the expanded
    `subagent` group (background explore, pulled from the registry) must word the
    same running count identically — that sameness is the whole point of the two
    surfaces sharing a shape. 0 is the beat before the subagent's first tool
    call and says nothing worth a segment.
    """
    return [count_phrase(count, "tool")] if count > 0 else []

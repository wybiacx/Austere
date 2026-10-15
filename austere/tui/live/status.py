"""常驻状态栏：审批模式、模型、plan 标记、后台芯片、context 量表。

文件名是 `status.py` 而不是目标结构草图里的 `status_row.py`：包门面要再导出
`status_row()` 这个函数，同名子模块会被它在包命名空间里盖掉——`austere.tui.live.
status_row` 会解析成函数而不是模块，monkeypatch 的点名寻址当场就找不到路。

这一行是 height=1 且 wrap_lines=False 的 Window，超长会被**裁掉**而不是折行，
所以量表有一条降级阶梯：完整量表 → 只留百分比 → 整块不显示。
"""

from __future__ import annotations

import math
import shutil

from prompt_toolkit.utils import get_cwidth

from austere.tui import messages
from austere.tui.layout import LABEL_SEP, count_phrase
from austere.tui.live.view import StatusRowView
from austere.tui.theme import GLYPHS

# Approval mode color, keyed by `approval_mode_label` output. Each mode is a
# distinct hue: green (manual) → teal (auto edits) → red (full auto). See
# PROMPT_STYLE `toolbar.mode.*`.
_APPROVAL_MODE_STYLE = {
    "manual": "class:toolbar.mode.manual",
    "auto edits": "class:toolbar.mode.auto_edits",
    "auto": "class:toolbar.mode.full_auto",
}
# Symmetric with the 2-column left inset the status row opens with.
_CONTEXT_STATUS_RIGHT_PADDING = 2
# Ten cells so one cell reads as one tenth without arithmetic.
_CONTEXT_GAUGE_CELLS = 10
_CONTEXT_STATUS_MIN_GAP = 2


def status_row(view: StatusRowView) -> list[tuple[str, str]]:
    mode_style = _APPROVAL_MODE_STYLE.get(view.approval, "class:toolbar.mode.manual")
    sep = ("class:toolbar.sep", LABEL_SEP)
    toolbar: list[tuple[str, str]] = [
        # 2-col left inset so the row aligns under the banner and never
        # touches the terminal edge (the right keeps its own gap below).
        ("", "  "),
        # Mode leads, color-coded by autonomy; the model trails in a dim
        # gray so the mode — the thing the user toggles — carries the eye.
        (mode_style, view.approval),
        ("", "   "),
        ("class:toolbar.model", view.model),
        sep,
        ("class:toolbar.model", view.reasoning),
    ]
    # Live query (like approval_mode_label): plan mode persists across
    # turns, so the chip must track the session, not the last apply_status.
    if view.plan_active:
        toolbar += [sep, ("class:toolbar.value", messages.text("live.status.plan"))]
    # Background chips sit before the context gauge, so their width is part
    # of `used` below and the gauge's existing degradation ladder absorbs
    # the pressure. They get no ladder of their own: the whole segment is
    # ~24 columns at its widest, and it reports work the user started and
    # can still act on, which outranks a budget indicator that already
    # knows how to shrink.
    for key, count in view.chips:
        style = "class:toolbar.chip.focused" if key == view.panel.focused_chip else "class:toolbar.chip"
        toolbar += [sep, (style, count_phrase(count, key))]
    if view.panel.focused_chip is not None and view.panel.expanded_chip is None:
        # A focused chip is the one moment nothing else says what Enter does.
        # An open panel carries its own legend on its frame (D48).
        toolbar += [sep, ("class:toolbar.hint", messages.hint("live.panel.keys.open"))]
    status = view.context
    # No budget to measure against (headless, or before the first step):
    # bail out before the terminal-size ioctl, there is nothing to place.
    if status.compact_at_tokens <= 0:
        return toolbar
    target_width = max(0, shutil.get_terminal_size((80, 24)).columns - _CONTEXT_STATUS_RIGHT_PADDING)
    used = sum(get_cwidth(fragment) for _style, fragment in toolbar)
    # The status Window is height=1 with wrap_lines=False (see controls/input_app),
    # so an over-long row is CLIPPED, not wrapped: a gauge that does not fit
    # would render with its percentage sheared off — a bar with no scale.
    # Degrade instead: full gauge → percentage only → drop the indicator.
    for with_gauge in (True, False):
        context = _context_status_fragments(
            status.context_tokens,
            status.compact_at_tokens,
            status.context_overflow_tokens,
            gauge=with_gauge,
        )
        gap = target_width - used - sum(get_cwidth(fragment) for _style, fragment in context)
        if gap >= _CONTEXT_STATUS_MIN_GAP:
            toolbar += [("", " " * gap), *context]
            break
    return toolbar


def _context_status_fragments(
    context_tokens: object,
    context_limit_tokens: object,
    overflow_tokens: object = 0,
    *,
    gauge: bool = True,
) -> list[tuple[str, str]]:
    """Render the context gauge: a continuous rule whose head is 'used'.

    No standing label — the gauge plus its percentage is the whole indicator.
    The percentage takes the level's own style rather than a fixed bright
    white, so the brightest thing on the row is never a 1% reading.

    `gauge=False` returns the percentage alone, for terminals too narrow to
    fit the track (see the degradation ladder in `status_row`).
    """
    used = coerce_nonnegative_int(context_tokens)
    limit = coerce_nonnegative_int(context_limit_tokens)
    overflow = coerce_nonnegative_int(overflow_tokens)
    if limit <= 0:
        return []
    ratio = used / limit
    level = _context_status_level(ratio, overflow)
    cells = _CONTEXT_GAUGE_CELLS
    # The reading and the track are two views of one number and must never
    # contradict each other, so both clamp on the same three branches. Rounding
    # alone breaks it at BOTH ends: 500/180_000 lights a cell but rounds to 0%,
    # and 995/1000 rounds to 100% while the track still holds a cell back.
    # "100%" is also the only signal that compaction has actually fired — an
    # amber 100% that has NOT compacted would make that unreadable.
    if not used:
        filled, pct = 0, 0
    elif ratio >= 1:
        filled, pct = cells, min(999, round(ratio * 100))
    else:
        # Ceil so any real usage lights the first cell; hold back the last cell
        # and the last percent so "nearly there" never renders as "there".
        filled = min(cells - 1, math.ceil(ratio * cells))
        pct = min(99, max(1, round(ratio * 100)))
    if not gauge:
        return [(f"class:toolbar.ctx.{level}", f"{pct}%")]
    # A full empty track at 0% is intentional — it keeps the block's width
    # constant, so the right-aligned indicator never jumps sideways as usage
    # crosses 1%. (The old code drew nothing at 0% because a row of hollow ▱
    # read as unticked checkboxes; a plain rule does not have that problem.)
    return [
        (f"class:toolbar.ctx.{level}", GLYPHS["gauge_filled"] * filled),
        ("class:toolbar.ctx.empty", GLYPHS["gauge_empty"] * (cells - filled)),
        (f"class:toolbar.ctx.{level}", f" {pct}%"),
    ]


def _context_status_level(ratio: float, overflow_tokens: int) -> str:
    # The denominator is the COMPACTION TRIGGER (with minimum headroom),
    # not the model's hard limit — 100% means "compaction
    # fires", not "context blown". So red is reserved for the point where
    # content actually starts being dropped or summarized; anything lower would
    # leave the row red through the back half of every long session and train
    # the eye to ignore it.
    #
    # `overflow_tokens > 0` is subsumed by `ratio >= 1` today: both are measured
    # against the same compact_trigger_tokens result, so overflow
    # implies the ratio already crossed. It stays as insurance in case those two
    # budgets ever diverge — do not "simplify" it away without re-checking that.
    if overflow_tokens > 0 or ratio >= 1:
        return "danger"
    if ratio >= 0.75:
        return "warn"
    return "calm"


def coerce_nonnegative_int(value: object) -> int:
    """状态栏读数的防御性取整：缺失 / 畸形 / 负数一律读作 0。

    公开而不是私有，是因为 adapter 的 `_context_status()` 兜底分支也要用它——
    会话查询失败时它从状态字典（值类型是 `object`）拼 `ContextStatusView`，
    而那三个字段声明是 int。同一条取整规则只能有一处。
    """
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    return max(0, number)

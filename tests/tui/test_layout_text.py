"""layout.text 单行截断原语的边界守卫（doc/tui_unification.md 阶段 3A）。

`truncate` 是全 TUI 单行截断的唯一实现；此前只有 wake notice / task panel /
wizard 的行为测试间接覆盖。3B 要把字符计数版翻转进来，这些边界正是易改坏处。
"""

from __future__ import annotations

from rich.cells import cell_len

from austere.tui.layout import ELLIPSIS, LABEL_SEP, truncate
from austere.tui.theme import GLYPHS


def test_truncate_non_positive_width_yields_empty():
    assert truncate("abc", 0) == ""
    assert truncate("abc", -3) == ""


def test_truncate_exact_fit_is_returned_unchanged():
    assert truncate("abcde", 5) == "abcde"
    assert truncate("宽字符", 6) == "宽字符"


def test_truncate_overflow_ends_with_ellipsis_within_budget():
    out = truncate("x" * 30, 20)
    assert out == "x" * 19 + ELLIPSIS
    assert cell_len(out) == 20


def test_truncate_never_splits_a_wide_char():
    # 宽字符占 2 cell：budget=11 时第 6 个字放不下，让位后总宽 11 而不是 12。
    out = truncate("宽字符文本" * 6, 12)
    assert out == "宽字符文本" + ELLIPSIS
    assert cell_len(out) == 11


def test_truncate_degenerates_to_bare_ellipsis_when_nothing_fits():
    # width=1 或 2 均放不下任何 2-cell 字符，只剩截断标记本身。
    assert truncate("宽字符", 1) == ELLIPSIS
    assert truncate("宽字符", 2) == ELLIPSIS


def test_text_primitives_are_backed_by_the_glyph_tokens():
    # 省略号与分隔符只在 token 层定义一次（不变量 1 的文本部分）。
    assert ELLIPSIS == GLYPHS["ellipsis"]
    assert LABEL_SEP == f" {GLYPHS['label_sep']} "
    assert truncate("x" * 9, 5).endswith(GLYPHS["ellipsis"])

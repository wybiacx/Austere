"""layout 文本/时长原语的边界守卫（doc/tui_unification.md 阶段 3A/3B）。

`truncate`/`compact` 是全 TUI 单行截断的唯一实现，`format_duration` 是时长
展示的唯一策略（D15/D16）；此前只有 wake notice / task panel / wizard 的
行为测试间接覆盖，这些边界正是后续阶段易改坏处。
"""

from __future__ import annotations

from rich.cells import cell_len

from austere.tui.layout import (
    ELLIPSIS,
    LABEL_SEP,
    compact,
    format_duration,
    format_turn_duration,
    rotate_word,
    truncate,
)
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


def test_compact_collapses_whitespace_then_truncates_by_cells():
    assert compact("a  b\n\tc") == "a b c"
    assert compact("", 10) == ""
    out = compact("宽 字\n符" * 10, 12)
    assert cell_len(out) <= 12
    assert out.endswith(ELLIPSIS)


def test_format_duration_whole_second_strategy():
    # D16 整秒制：0 / 亚秒 ms / 整秒截断 / 60s 起进分钟（无小时桶）。
    assert format_duration(0) == "0s"
    assert format_duration(-5) == "0s"
    assert format_duration(450) == "450ms"
    assert format_duration(999) == "999ms"
    assert format_duration(1000) == "1s"
    assert format_duration(1234) == "1s"
    assert format_duration(59_900) == "59s"
    assert format_duration(60_000) == "1m 0s"
    assert format_duration(87_000) == "1m 27s"
    assert format_duration(190_600) == "3m 10s"
    assert format_duration(3_661_000) == "61m 1s"


def test_format_turn_duration_feeds_whole_seconds():
    # turn 级喂入口：亚秒一律落回 `0s`，绝不漏出毫秒档。
    assert format_turn_duration(0.0) == "0s"
    assert format_turn_duration(0.95) == "0s"
    assert format_turn_duration(41.5) == "41s"
    assert format_turn_duration(87.45) == "1m 27s"


def test_rotate_word_never_offers_the_current_word(monkeypatch):
    # D8 的两个消费者（turn 完成词、流式状态词）共用这一份实现：候选集必须
    # 先剔除上一次的词，随机只在剩下的里选。
    captured: list[str] = []

    def fake_choice(choices):
        captured.extend(choices)
        return choices[0]

    monkeypatch.setattr("austere.tui.layout.text.random.choice", fake_choice)

    assert rotate_word(("a", "b", "c"), "b") == "a"
    assert "b" not in captured


def test_rotate_word_falls_back_when_the_vocabulary_is_exhausted():
    # 单词表：剔除 current 后候选为空，回落到全表而不是抛 IndexError。
    assert rotate_word(("only",), "only") == "only"

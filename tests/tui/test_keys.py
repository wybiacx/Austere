"""键位表 — 排版约定与两张表的一致性（doc/tui_unification.md 阶段 10，D22）。

「提示里写的键在控件上真的绑过」是跨模块的事，归 `test_tui_structure.py`；这里
只管 `keys.py` 自己：写法符不符合裁决的那一套，以及两张表有没有对齐。
"""

from __future__ import annotations

import re

import pytest

from austere.tui.keys import KEY_BINDINGS, KEY_NAMES, key, key_syntax


def test_key_names_and_bindings_describe_the_same_set():
    # 少一条，结构守卫就对那个名字静默放行——它按 KEY_BINDINGS 查绑定。
    assert sorted(KEY_NAMES) == sorted(KEY_BINDINGS)


def test_modifier_keys_are_title_case_and_joined_with_plus():
    # D22：`Ctrl+J` 而不是 `ctrl+j` / `ctrl-j` / `C-j`。
    offenders = [
        name
        for name, display in KEY_NAMES.items()
        if "+" in display and not re.fullmatch(r"(?:Ctrl|Shift|Alt)\+[A-Z][a-z]*", display)
    ]
    assert offenders == []


def test_word_keys_are_title_case():
    # `Esc` / `Enter` / `Space`，不是 `esc` / `ESC`。`x` 是键帽上的字母本身，
    # 按「单字符」放行；带 `+` 的组合键由上一条按整体形状判（`str.capitalize()`
    # 会把 `Shift+Tab` 压成 `Shift+tab`，在这里用它是错的判据）。
    offenders = [
        name
        for name, display in KEY_NAMES.items()
        for word in display.split()
        if len(word) > 1 and "+" not in word and word[0].isalpha() and word != word.capitalize()
    ]
    assert offenders == []


def test_arrow_keys_are_bare_glyph_pairs():
    # D22：`↑↓` / `←→`，不是 `↑/↓` / `←/→` / `<-/->`。
    arrows = {name: display for name, display in KEY_NAMES.items() if re.search(r"[←→↑↓]", display)}
    assert arrows == {"down": "↓", "up_down": "↑↓", "left_right": "←→"}


def test_key_raises_on_an_unknown_name():
    # 文案缺 key 会降级成可见占位符（渲染不该为一个词条崩掉），键位名相反：
    # 它是标识符，写错了只能是打字错误，该在测试里当场现形。
    with pytest.raises(KeyError):
        key("ctrl_shift_meta_hyper")


def test_key_syntax_joins_alternatives_for_the_help_screen():
    assert key_syntax("alt_v", "ctrl_v") == "Alt+V / Ctrl+V"
    assert key_syntax("esc_esc") == "Esc Esc"

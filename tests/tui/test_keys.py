"""键位名与绑定表的键集合一致；提示的真实接线由 test_tui_structure.py 验证。"""

from __future__ import annotations

from austere.tui.keys import KEY_BINDINGS, KEY_NAMES


def test_key_names_and_bindings_describe_the_same_set():
    # 少一条，结构守卫就对那个名字静默放行——它按 KEY_BINDINGS 查绑定。
    assert sorted(KEY_NAMES) == sorted(KEY_BINDINGS)

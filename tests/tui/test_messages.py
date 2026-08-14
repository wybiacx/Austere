"""文案目录的解析接口 — 回退纪律与占位符（doc/tui_unification.md 阶段 9C）。

覆盖的是**接口**而不是条目内容：条目本身由渲染快照守（纯重构、零差异），这里
守的是「只有一份目录」时容易被设计错的三件事——缺 key 的两级回退、只翻了一半
的 locale 不崩、漏传参数不炸掉整块渲染。

伪 locale 用真模块（`types.ModuleType`）注册进 `_LOCALES`，退出时原样摘除：
locale 模块的契约是「全部可选」，用真模块才能测到属性缺席的那条路。
"""

from __future__ import annotations

from types import ModuleType

import pytest

from austere.tui import messages
from austere.tui.messages import en

_FAKE = "zz-fake"


@pytest.fixture
def half_translated():
    """只翻了一半的 locale：有 `MESSAGES`（缺大部分键），没有词形表与复数规则。"""
    module = ModuleType(f"austere.tui.messages.{_FAKE}")
    module.MESSAGES = {"live.status.plan": "计划", "zz.only_here": "只有这里有"}
    messages._LOCALES[_FAKE] = module
    try:
        yield module
    finally:
        messages._LOCALES.pop(_FAKE, None)


def test_default_locale_resolves_the_catalog():
    assert messages.text("live.status.plan") == "plan"


def test_unknown_key_falls_back_to_itself():
    # 渲染永远不因为一个词条而崩：屏幕上留一个可见的点分串，静态守卫负责报红。
    assert messages.text("zz.no.such.key") == "zz.no.such.key"


def test_unknown_locale_resolves_to_the_default():
    assert messages.resolve_locale("zz-unregistered") == messages.DEFAULT_LOCALE
    assert messages.text("live.status.plan", locale="zz-unregistered") == "plan"


def test_half_translated_locale_uses_its_own_entry(half_translated):
    assert messages.text("live.status.plan", locale=_FAKE) == "计划"


def test_half_translated_locale_falls_back_per_key(half_translated):
    # 缺条目时回退默认 locale 的那一条，而不是整份目录二选一——「翻了一半」是
    # 翻译工作的常态，回退必须逐 key 生效。
    assert messages.text("screens.title.runs", locale=_FAKE) == "runs"


def test_half_translated_locale_without_wordforms_does_not_raise(half_translated):
    # 该 locale 没有 PLURALS / TENSES / plural_category：三者任何一项缺席都退回
    # 默认 locale 的那一项，直接属性访问会当场抛 AttributeError。
    assert messages.plural_forms("file", locale=_FAKE) == en.PLURALS["file"]
    assert messages.tense_forms("read", locale=_FAKE) == en.TENSES["read"]
    assert messages.plural_category(1, locale=_FAKE) == "one"


def test_named_placeholders_are_filled():
    assert messages.text("adapter.approval_mode", mode="auto edits") == "approval mode: auto edits"


def test_missing_parameter_stays_visible_instead_of_raising():
    # 漏传一个参数是排版缺陷，不该炸掉整块渲染：屏幕上留一个可见的 `{mode}`。
    assert messages.text("adapter.approval_mode") == "approval mode: {mode}"


def test_missing_parameter_with_a_format_spec_also_stays_visible():
    # `format_map` 把 spec 交给值自己的 `__format__`，所以占位符不能是普通 str
    # ——对 str 施加 `%` 会抛 ValueError，正好在最该容错的那条路上崩掉。
    assert messages.text("tools.subagent.cache_hit") == "cache {rate:.0%}"


def test_every_catalog_template_renders():
    # 一条带未转义 `{` 的条目会在渲染期抛 ValueError，且只有跑到那个界面才发现。
    # 全参数缺席地 format 一遍是最便宜的兜底：它同时钉住花括号转义与格式说明符
    # 在缺参路径上的可渲染性。汇总报告而不是逐 key 参数化——235 条冒烟不该占掉
    # 全仓 collected 的十分之一。
    offenders = []
    for key in sorted(en.MESSAGES):
        try:
            messages.text(key)
        except Exception as exc:  # noqa: BLE001 — 报告全部，不在第一条上停
            offenders.append(f"{key} -> {type(exc).__name__}: {exc}")
    assert offenders == [], f"catalog templates that do not render: {offenders}"


def test_extra_parameters_are_ignored():
    assert messages.text("live.status.plan", unused="x") == "plan"


def test_format_spec_in_the_catalog_is_honored():
    # 数字的呈现随 locale 变（百分号的位置、千分位），所以格式说明符也归目录。
    assert messages.text("tools.subagent.cache_hit", rate=0.5) == "cache 50%"


def test_key_is_positional_only():
    # 条目里叫 `{key}` 的占位符（wizard 的回退提示就有一个）不能与形参撞名。
    rendered = messages.text(
        "controls.wizard.fallback.prompt",
        index=1,
        total=2,
        title="t",
        labels="[1]a",
        key=2,
    )
    assert rendered == "1/2 t [1]a [2]输入你的看法"

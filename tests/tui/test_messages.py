"""文案目录的解析接口 — 回退纪律与占位符（D11）。

覆盖的是**接口**而不是条目内容：条目本身由渲染快照守（纯重构、零差异），这里
守的是「只有一份目录」时容易被设计错的三件事——缺 key 的两级回退、只翻了一半
的 locale 不崩、漏传参数不炸掉整块渲染。

伪 locale 用真模块（`types.ModuleType`）注册进 `_LOCALES`，退出时原样摘除：
locale 模块的契约是「全部可选」，用真模块才能测到属性缺席的那条路。
"""

from __future__ import annotations

from string import Formatter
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
    assert messages.text("adapter.kill_failed", error="no such task") == "kill failed: no such task"


def test_missing_parameter_stays_visible_instead_of_raising():
    # 漏传一个参数是排版缺陷，不该炸掉整块渲染：屏幕上留一个可见的 `{mode}`。
    assert messages.text("adapter.kill_failed") == "kill failed: {error}"


def test_missing_parameter_with_a_format_spec_also_stays_visible(monkeypatch):
    # `format_map` 把 spec 交给值自己的 `__format__`，所以占位符不能是普通 str
    # ——对 str 施加 `%` 会抛 ValueError，正好在最该容错的那条路上崩掉。
    monkeypatch.setitem(en.MESSAGES, "zz.percent", "cache {rate:.0%}")
    assert messages.text("zz.percent") == "cache {rate:.0%}"


def test_every_catalog_template_renders():
    # 一条带未转义 `{` 的条目会在渲染期抛 ValueError，且只有跑到那个界面才发现。
    # 全参数缺席地 format 一遍是最便宜的兜底：它同时钉住花括号转义与格式说明符
    # 在缺参路径上的可渲染性。汇总报告而不是逐 key 参数化——235 条冒烟不该占掉
    # 全仓 collected 的十分之一。
    #
    # 每个已注册的 locale 都跑：翻译是最容易把 `{` 写漏的地方，而目录守卫一度
    # 只看 `en`，一份新 locale 是完全没有守卫的。
    offenders = []
    for locale in sorted(messages._LOCALES):
        for key in sorted(_catalog(locale)):
            try:
                messages.text(key, locale=locale)
            except Exception as exc:  # noqa: BLE001 — 报告全部，不在第一条上停
                offenders.append(f"{locale}:{key} -> {type(exc).__name__}: {exc}")
    assert offenders == [], f"catalog templates that do not render: {offenders}"


# ── 非默认 locale 的目录守卫（D25） ──────────────────────────────────────────


def _catalog(locale: str) -> dict[str, str]:
    return getattr(messages._LOCALES[locale], "MESSAGES", {})


def _translated_locales() -> list[str]:
    return sorted(name for name in messages._LOCALES if name != messages.DEFAULT_LOCALE)


def test_translations_only_use_keys_the_default_catalog_defines():
    # 翻译里多出来的键**永远不会被渲染**——渲染层持有的是默认目录那份 key。它不会
    # 报错，只是一条谁也看不见的条目。改名一个 key 时最容易留下这种孤儿。
    offenders = {
        locale: sorted(set(_catalog(locale)) - set(en.MESSAGES))
        for locale in _translated_locales()
        if set(_catalog(locale)) - set(en.MESSAGES)
    }
    assert offenders == {}, f"translated keys with no entry in the default catalog: {offenders}"


def test_translations_carry_the_same_placeholders_as_the_default_entry():
    # 占位符是**契约**：渲染层按默认条目的占位符传参。翻译多写一个，屏幕上就多一个
    # 可见的 `{name}`；少写一个则是静默丢信息（`format_map` 忽略多余实参）。
    offenders = []
    for locale in _translated_locales():
        for key, template in sorted(_catalog(locale).items()):
            if key not in en.MESSAGES:
                continue  # 上一条守卫的事
            expected = _placeholders(en.MESSAGES[key])
            actual = _placeholders(template)
            if actual != expected:
                offenders.append(f"{locale}:{key} has {sorted(actual)}, default has {sorted(expected)}")
    assert offenders == [], f"translated entries with mismatched placeholders: {offenders}"


def _placeholders(template: str) -> set[str]:
    """条目里的具名占位符。

    借 `string.Formatter().parse` 而不是写正则：`text()` 走的就是 `format_map`，
    用同一个解析器才不会与它分叉。手写的 `\\{([a-z_]\\w*)…\\}` 有两处盲区——转义的
    `{{x}}` 会被当成占位符 `x`，大写开头的名字则整个看不见。
    """
    return {name for _literal, name, _spec, _conversion in Formatter().parse(template) if name}


def test_extra_parameters_are_ignored():
    assert messages.text("live.status.plan", unused="x") == "plan"


def test_format_spec_in_the_catalog_is_honored(monkeypatch):
    # 数字的呈现随 locale 变（百分号的位置、千分位），所以格式说明符也归目录。
    monkeypatch.setitem(en.MESSAGES, "zz.percent", "cache {rate:.0%}")
    assert messages.text("zz.percent", rate=0.5) == "cache 50%"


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
    assert rendered == "1/2 t [1]a [2]your own answer"


def test_hint_item_splits_the_leading_key_run_from_the_action():
    # A legend styles the keys apart from what they do; the split follows the
    # entry's own template, so key names with spaces in them stay whole.
    assert messages.hint_item("live.panel.keys.close") == ("← / esc", "close")
    assert messages.hint_item("controls.select.hint.confirm", keys="1-3 / enter") == ("1-3 / enter", "confirm")
    assert messages.hint_item("controls.wizard.hint.paste") == ("alt+v / ctrl+v", "paste")


def test_hint_item_keeps_an_entry_without_leading_keys_whole():
    assert messages.hint_item("controls.wizard.hint.next") == "next row advances"
    assert messages.hint_item("zz.missing") == "zz.missing"


# ── app 交来的结构化提示（D56） ──────────────────────────────────────────────


def test_every_app_notice_code_has_a_catalog_entry_with_exactly_its_params():
    # app 只登记 code 与参数名，文案住目录：缺条目会把 `notice.<code>` 原样上屏，
    # 占位符与登记参数不一致则是可见的 `{name}` 或静默丢值。
    from austere.app.notices import NOTICE_SPECS

    offenders = []
    for code, spec in sorted(NOTICE_SPECS.items()):
        key = f"notice.{code}"
        if key not in en.MESSAGES:
            offenders.append(f"{key}: missing")
        elif _placeholders(en.MESSAGES[key]) != set(spec.params):
            offenders.append(f"{key}: has {sorted(_placeholders(en.MESSAGES[key]))}, registered {sorted(spec.params)}")
    orphans = sorted(key for key in en.MESSAGES if key.startswith("notice.") and key[7:] not in NOTICE_SPECS)
    assert offenders == [], f"notice catalog entries out of step with NOTICE_SPECS: {offenders}"
    assert orphans == [], f"notice catalog entries no code uses: {orphans}"

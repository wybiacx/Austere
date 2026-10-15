"""文案目录 — 用户可见字符串与词形数据的唯一来源（层 ①，与 `theme.py` 平级）。

两者都是「渲染期按 key 解析的资源」，一个解析外观、一个解析文本；分开而不是把
文案塞进 theme，是为了不让「换主题」与「换语言」耦合成一件事。目录是包而不是
文件，因为每个 locale 是一份独立可替换的条目集。

一个 locale 是一个**包**（`en/`）：`wordforms.py` 存复数/时态这类语法形态，
`catalog.py` 存用户可见的整句条目。缺 key 时回退默认 locale 的行为有测试
覆盖，避免接口在「只有一份目录」的条件下被设计成事实上的常量表。

locale 的**来源**已由 D12 裁决为 `~/.austere/setting.json` 的运行期 knob，但
**尚未接线**（接线要改 `app/config.py` 与 `cli.py`）：`locale=None` 恒解析为
默认 locale，不读环境变量、不读 `setting.json`。全部访问器都收 `locale` 形参，
接线时只改 `resolve_locale` 一处。
"""

from __future__ import annotations

import re
from types import ModuleType

from austere.tui.keys import hint_tokens
from austere.tui.messages import en, zh_CN

DEFAULT_LOCALE = "en"

#: 已注册的 locale。加第二种语言 = 加一个包 + 这里一行。
#:
#: locale 模块的契约是**全部可选**：`PLURALS`、`TENSES`、`plural_category` 任何
#: 一项缺席都退回默认 locale 的那一项。三者要求一致，不能一项兜底两项直接属性
#: 访问——那样一份「只翻了一半」的 locale（翻译工作的常态）会在渲染期抛
#: `AttributeError`，而它本该正是回退路径存在的理由。
#:
#: `zh-CN` 就是那样一份（D25）：只有 wizard 那批条目，没有词形数据，
#: 于是回退路径在一份真实 locale 上被走通，而不是只在测试的假 locale 上。注册名
#: 用 BCP 47 的连字符，包名用下划线（Python 标识符）。
_LOCALES: dict[str, ModuleType] = {DEFAULT_LOCALE: en, "zh-CN": zh_CN}


def resolve_locale(locale: str | None = None) -> str:
    """把请求的 locale 归一为已注册的名字；未知或未指定时用默认。

    D12 裁决了来源但未接线，所以 `None` 不触发任何探测——它就是「用默认」。
    """
    if locale is not None and locale in _LOCALES:
        return locale
    return DEFAULT_LOCALE


def _table(locale: str, name: str) -> dict:
    return getattr(_LOCALES[locale], name, {})


def plural_category(count: int, *, locale: str | None = None) -> str:
    """该 locale 下 `count` 落在哪个 CLDR 复数类别。

    规则缺席时用默认 locale 的规则——而不是「有词形就必然有规则」：词形是数据，
    规则是语法，一份只补了几个词条的 locale 完全可能还没写自己的规则。
    """
    category = getattr(_LOCALES[resolve_locale(locale)], "plural_category", None)
    return en.plural_category(count) if category is None else str(category(count))


def plural_forms(key: str, *, locale: str | None = None) -> dict[str, str] | None:
    """名词 `key` 的各复数形式；该 locale 没有这条时回退默认 locale。

    两级都没有则返回 `None`——调用方（`layout/counting.count_phrase`）会原样用
    key 本身，渲染永远不因为一个缺失的词条而崩。真正的兜底是守卫：
    `tests/tui/test_tui_structure.py` 断言渲染层用到的每个**字面量** key 都在
    表里，`tests/tui/test_layout_counting.py` 断言变量实参那几张源表里的键也在。
    """
    resolved = resolve_locale(locale)
    forms = _table(resolved, "PLURALS").get(key)
    if forms is None and resolved != DEFAULT_LOCALE:
        forms = en.PLURALS.get(key)
    return forms


def tense_forms(key: str, *, locale: str | None = None) -> tuple[str, str] | None:
    """动作 `key` 的 (现在分词, 过去式)；缺条目时同样回退默认 locale。"""
    resolved = resolve_locale(locale)
    forms = _table(resolved, "TENSES").get(key)
    if forms is None and resolved != DEFAULT_LOCALE:
        forms = en.TENSES.get(key)
    return forms


class _MissingParam:
    """漏传的具名参数在屏幕上留下的可见占位符。

    不是普通字符串：条目可以带格式说明符（`cache {rate:.0%}`），而 `format_map`
    会把 spec 交给值自己的 `__format__`——对 `str` 施加 `%` 会抛 `ValueError`，
    正好在最该容错的那条路上崩掉。这里自己实现 `__format__`，把 spec 原样写回
    占位符里（`{rate:.0%}`），屏幕上看到的就是条目里写的那一段。
    """

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def __format__(self, spec: str) -> str:
        return "{" + self.name + (f":{spec}" if spec else "") + "}"

    def __str__(self) -> str:
        return "{" + self.name + "}"

    __repr__ = __str__


class _LenientParams(dict):
    """漏传的具名参数原样保留成 `{name}`，而不是抛 `KeyError`。

    一条文案漏了一个参数是排版缺陷，不该炸掉整块渲染——屏幕上留一个可见的
    `{name}` 既不掩盖问题也不吞掉周围的内容。真正的兜底是守卫（见
    `tests/tui/test_tui_structure.py` 的目录守卫族）。
    """

    def __missing__(self, key: str) -> _MissingParam:
        return _MissingParam(key)


def text(key: str, /, *, locale: str | None = None, **params: object) -> str:
    """文案条目 `key` 的成句结果；`params` 填入条目自带的具名占位符。

    `key` 是**仅位置**形参：条目里叫 `{key}` 的占位符（wizard 的回退提示就有
    一个）否则会与它撞名，报 `TypeError: got multiple values for argument`。

    与 `plural_forms` 同纪律的两级回退：该 locale 没有这条时取默认 locale 的，
    两级都没有则原样返回 key 本身。渲染永远不因为一个词条而崩，一份「只翻了
    一半」的目录（翻译工作的常态）照样能上屏。

    条目里的字面花括号必须在目录里转义成 `{{` / `}}`——本函数走 `format_map`。
    """
    template = _template(key, locale)
    if template is None:
        return key
    return template.format_map(_LenientParams(params))


def _template(key: str, locale: str | None) -> str | None:
    resolved = resolve_locale(locale)
    template = _table(resolved, "MESSAGES").get(key)
    if template is None and resolved != DEFAULT_LOCALE:
        template = en.MESSAGES.get(key)
    return template


def hint(key: str, /, *, locale: str | None = None, **params: object) -> str:
    """键位提示条目：`keys.hint_tokens()` 自动注入，调用方只传自己的变量。

    提示条目写成 `"{esc} {hint}"` 而不是 `"Esc {hint}"`，键位名才有唯一来源
    （不变量 13）；自动注入是为了让二十来个渲染点不必逐个把整张键位表当实参
    抄一遍。与目录既有的 `{ellipsis}` 注入是同一模式——token 值以具名占位符
    进条目，条目本身仍然成句。

    调用方的 `params` 压过键位名：同名时是调用方在说话，且键位表加一个名字
    不该悄悄改变某个已有条目的填充结果。
    """
    return text(key, locale=locale, **{**hint_tokens(), **params})


# The run of placeholders a hint entry opens with: `{keys}`, `{esc}`,
# `{alt_v}{key_alt_sep}{ctrl_v}`.
_LEADING_PLACEHOLDERS = re.compile(r"^(?:\{[a-z_]+\})+")


def hint_item(key: str, /, *, locale: str | None = None, **params: object) -> str | tuple[str, str]:
    """A hint entry split into `(keys, action)` for a legend that styles the
    two apart; the plain hint text when the entry does not open with keys.

    The split follows the entry's own template — the leading run of
    placeholders is the key part — so it holds for whatever keys a locale
    writes and however many spaces the key names contain (`1-9 / enter`).
    """
    template = _template(key, locale)
    if template is None:
        return key
    values = _LenientParams({**hint_tokens(), **params})
    match = _LEADING_PLACEHOLDERS.match(template)
    if match is None:
        return template.format_map(values)
    return match.group(0).format_map(values), template[match.end() :].lstrip(" ").format_map(values)


__all__ = [
    "DEFAULT_LOCALE",
    "hint",
    "hint_item",
    "plural_category",
    "plural_forms",
    "resolve_locale",
    "tense_forms",
    "text",
]

"""文案目录 — 用户可见字符串与词形数据的唯一来源（层 ①，与 `theme.py` 平级）。

两者都是「渲染期按 key 解析的资源」，一个解析外观、一个解析文本；分开而不是把
文案塞进 theme，是为了不让「换主题」与「换语言」耦合成一件事。目录是包而不是
文件，因为每个 locale 是一份独立可替换的条目集。

阶段 9B 只建了**词形段**——复数形式表、时态词对表，以及各 locale 自己的复数
类别规则；用户可见的整句条目由阶段 9C 迁入。缺 key 时回退默认 locale 的行为在
本阶段就位并有测试覆盖，避免接口在「只有一份目录」的条件下被设计成事实上的
常量表。

locale 的**来源**（运行期 knob / CLI flag / 系统探测）是 D12，尚未裁决：本阶段
`locale=None` 恒解析为默认 locale，不读环境变量、不读 `setting.json`。全部访问器
都收 `locale` 形参，来源定了只需改 `resolve_locale` 一处。
"""

from __future__ import annotations

from types import ModuleType

from austere.tui.messages import en

DEFAULT_LOCALE = "en"

#: 已注册的 locale。加第二种语言 = 加一个模块 + 这里一行。
#:
#: locale 模块的契约是**全部可选**：`PLURALS`、`TENSES`、`plural_category` 任何
#: 一项缺席都退回默认 locale 的那一项。三者要求一致，不能一项兜底两项直接属性
#: 访问——那样一份「只翻了一半」的 locale（翻译工作的常态）会在渲染期抛
#: `AttributeError`，而它本该正是回退路径存在的理由。
_LOCALES: dict[str, ModuleType] = {DEFAULT_LOCALE: en}


def resolve_locale(locale: str | None = None) -> str:
    """把请求的 locale 归一为已注册的名字；未知或未指定时用默认。

    D12 未裁决，所以 `None` 不触发任何探测——它就是「用默认」。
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


__all__ = [
    "DEFAULT_LOCALE",
    "plural_category",
    "plural_forms",
    "resolve_locale",
    "tense_forms",
]

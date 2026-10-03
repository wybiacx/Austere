"""计数格式化器与词形目录（D14）。

守两件事：
- `count_phrase` 是全 TUI 唯一的「数字 + 名词」生成点，类别选择、千位分隔、
  无名词与未知词条各走哪条分支；
- `austere.tui.messages` 的 locale 解析与**缺 key 回退**真的成立。回退路径只有
  接入第二种语言时才走得到，所以这里注入一份只覆盖少量键的伪 locale 来跑它
  ——要避免的是「接口在只有一份目录的条件下被设计成事实上的常量表」。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from austere.tui import messages
from austere.tui.layout import count_phrase, omitted_earlier_note, omitted_more_note, read_only_tally_verb
from austere.tui.layout.counting import _GIT_TALLY, _READ_ONLY_TALLY, read_only_tally_noun_key
from austere.tui.messages import en


def test_count_phrase_picks_the_category_by_count():
    assert count_phrase(1, "file") == "1 file"
    assert count_phrase(2, "file") == "2 files"
    # 0 与负数都是 other：英语的 `one` 只认 1。
    assert count_phrase(0, "file") == "0 files"
    assert count_phrase(-1, "file") == "-1 files"
    # 不规则复数是数据不是形态学猜测。
    assert count_phrase(1, "match") == "1 match"
    assert count_phrase(3, "match") == "3 matches"
    # 多词名词整条成词。
    assert count_phrase(1, "diff line") == "1 diff line"
    assert count_phrase(4, "diff line") == "4 diff lines"


def test_count_phrase_without_a_noun_is_just_the_number():
    assert count_phrase(3) == "3"
    assert count_phrase(1, None) == "1"


def test_count_phrase_groups_thousands_only_when_asked():
    assert count_phrase(15234, "token", grouped=True) == "15,234 tokens"
    assert count_phrase(15234, "token") == "15234 tokens"
    # 分隔只在读得出数时施加：`f"{count:,}"` 对字符串会抛，而 grouped 的调用方
    # 与其他调用方一样可能拿到 provider JSON 里的值。
    assert count_phrase("15234", "token", grouped=True) == "15,234 tokens"
    assert count_phrase("abc", "token", grouped=True) == "abc tokens"


def test_count_phrase_leaves_an_unknown_key_verbatim():
    # 目录里没有的词条不静默造 `widgets`——那就是在代码里造第二份复数规则。
    # 词条齐全由 test_tui_structure 的穷尽守卫保证，不由运行期猜测保证。
    assert count_phrase(1, "widget") == "1 widget"
    assert count_phrase(2, "widget") == "2 widget"


def test_count_phrase_normalizes_digit_strings_from_json_results():
    # 工具结果是外部 JSON：`"1"` 必须选到单数栏，否则 `1 chars` 会从那一侧漏回来。
    assert count_phrase("1", "char") == "1 char"
    assert count_phrase("7", "char") == "7 chars"
    # 读不出数的值原样渲染并按 other 走。
    assert count_phrase("abc", "char") == "abc chars"
    assert count_phrase(None, "char") == "None chars"


def test_omitted_notes_run_through_the_same_formatter():
    assert omitted_more_note(1) == "… 1 more line"
    assert omitted_more_note(2, noun="result") == "… 2 more results"
    assert omitted_earlier_note(1) == "… 1 earlier line omitted"
    assert omitted_earlier_note(2) == "… 2 earlier lines omitted"


def test_read_only_tally_routes_labels_to_actions_and_nouns():
    assert read_only_tally_noun_key("Skill") == "skill"
    assert read_only_tally_verb("Skill", past=False) == "Loading"
    assert read_only_tally_verb("Skill", past=True) == "Loaded"
    assert count_phrase(1, "skill") == "1 skill"
    assert count_phrase(2, "skill") == "2 skills"
    assert read_only_tally_noun_key("Read") == "file"
    assert read_only_tally_noun_key("GitLog") == "command"
    assert read_only_tally_noun_key("SomeMcpTool") is None
    assert read_only_tally_verb("Read", past=False) == "Reading"
    assert read_only_tally_verb("Read", past=True) == "Read"
    # git_* 保留自己的标签，动作共用 run——子命令必须留在屏幕上。
    assert read_only_tally_verb("GitLog", past=True) == "Ran GitLog"
    assert read_only_tally_verb("GitLog", past=False) == "Running GitLog"
    # 外部只读工具没有词条，动词退回标签本身、名词退回空。
    assert read_only_tally_verb("SomeMcpTool", past=True) == "SomeMcpTool"


def test_plan_tallies_count_calls_not_distinct_files():
    for label, present, past in (
        ("WritePlan", "Writing plan", "Wrote plan"),
        ("UpdatePlan", "Updating plan", "Updated plan"),
    ):
        assert read_only_tally_noun_key(label) == "time"
        assert read_only_tally_verb(label, past=False) == present
        assert read_only_tally_verb(label, past=True) == past
    assert count_phrase(1, "time") == "1 time"
    assert count_phrase(2, "time") == "2 times"


def test_every_tally_key_is_in_the_catalog():
    # `test_tui_structure` 的穷尽守卫只静态收**字面量** noun；这两处的 noun 由
    # `read_only_tally_noun_key(label)` 算出来，它看不见。缺键时 `_plural_form`
    # 静默返回 key，那一处就永远是单一形态——所以源表自己要被断言穷尽：加一个
    # 只读工具（往 `_READ_ONLY_TALLY` 添一行）而忘了补词条，这里当场红。
    nouns = {noun for _action, noun in _READ_ONLY_TALLY.values()} | {_GIT_TALLY[1]}
    assert nouns <= set(en.PLURALS), f"tally nouns missing from PLURALS: {sorted(nouns - set(en.PLURALS))}"
    actions = {action for action, _noun in _READ_ONLY_TALLY.values()} | {_GIT_TALLY[0]}
    assert actions <= set(en.TENSES), f"tally actions missing from TENSES: {sorted(actions - set(en.TENSES))}"


def test_background_chip_keys_are_in_the_catalog():
    # 状态栏 chip 走 `count_phrase(count, key)`，key 是分组名，同样是变量实参。
    # 分组名在 `adapter.TerminalAdapter._background_chips` 里是内联字面量（另有
    # 四处方法按同名分支），没有可迭代的源表，所以这里是一份**镜像**而不是推导
    # ——加分组时要手动同步。真要去掉这份手抄，得先把分组名提成 adapter 的一张
    # 表，那属于 9D 拆 `live/` 时的活。
    assert {"shell", "subagent"} <= set(en.PLURALS)


def test_default_locale_resolution_ignores_unknown_names():
    assert messages.resolve_locale(None) == "en"
    assert messages.resolve_locale("en") == "en"
    assert messages.resolve_locale("zz-ZZ") == "en"


@pytest.fixture
def partial_locale(monkeypatch):
    """一份只覆盖少量键、且复数规则与英语不同的伪 locale。

    `xx` 把 2 也算 `one`（真实语言里存在这种双数式规则），所以「类别由 locale
    决定」这件事在断言里可辨——只回退数据、不回退规则。
    """
    module = SimpleNamespace(
        PLURALS={"file": {"one": "fichier", "other": "fichiers"}},
        TENSES={"read": ("Lisant", "Lu")},
        plural_category=lambda count: "one" if count in (1, 2) else "other",
    )
    monkeypatch.setitem(messages._LOCALES, "xx", module)
    return "xx"


@pytest.fixture
def half_translated_locale(monkeypatch):
    """只提供 PLURALS 的 locale——翻译工作进行到一半时的常态形状。"""
    module = SimpleNamespace(PLURALS={"file": {"one": "fichier", "other": "fichiers"}})
    monkeypatch.setitem(messages._LOCALES, "yy", module)
    return "yy"


def test_a_half_translated_locale_falls_back_instead_of_crashing(half_translated_locale):
    # 三张表的缺席要一视同仁地退回默认 locale。任何一项直接属性访问，都会让
    # 「只翻了一半」的目录在渲染期抛 AttributeError——而回退路径存在的理由正是
    # 这种形状。
    assert count_phrase(1, "file", locale=half_translated_locale) == "1 fichier"
    assert count_phrase(1, "match", locale=half_translated_locale) == "1 match"
    assert messages.tense_forms("read", locale=half_translated_locale) == en.TENSES["read"]
    assert messages.plural_category(1, locale=half_translated_locale) == "one"


def test_a_partial_locale_uses_its_own_entries(partial_locale):
    assert count_phrase(1, "file", locale=partial_locale) == "1 fichier"
    assert count_phrase(2, "file", locale=partial_locale) == "2 fichier"
    assert count_phrase(5, "file", locale=partial_locale) == "5 fichiers"


def test_a_partial_locale_falls_back_for_missing_entries(partial_locale):
    # `match` 不在伪 locale 里：词形回退默认 locale，但类别仍由伪 locale 的规则
    # 选——n=2 落 `one`，所以拿到的是英语的单数形式。
    assert count_phrase(2, "match", locale=partial_locale) == "2 match"
    assert count_phrase(5, "match", locale=partial_locale) == "5 matches"
    assert messages.tense_forms("search", locale=partial_locale) == en.TENSES["search"]
    assert messages.tense_forms("read", locale=partial_locale) == ("Lisant", "Lu")


def test_missing_everywhere_returns_none(partial_locale):
    assert messages.plural_forms("widget", locale=partial_locale) is None
    assert messages.tense_forms("widget", locale=partial_locale) is None

"""计数短语与时长：唯一的计数格式化器、只读批次的动作/名词路由、批次展示数量
策略、省略脚注文案、时长单一策略（turn 级表面、工具脚注与 /stats 共用）。

复数与时态的**词形**住在 `austere/tui/messages`，本模块只持规则：选哪一栏、
词序怎么摆、要不要千位分隔（D14）。"""

from __future__ import annotations

from austere.tui import messages
from austere.tui.layout.text import ELLIPSIS


def _plural_form(noun: str, count: int | None, *, locale: str | None = None) -> str:
    """`count` 下名词 `noun` 的词形；目录里没有这条时原样返回 key。

    不做「加 s」的兜底：静默造出目录里没有的复数形式，只会让一个缺失的词条
    看起来像是有意为之。词条齐全由结构守卫保证，不由运行期猜测保证。
    `count=None` 表示计数不可判读（见 `_as_count`），按 `other` 走。
    """
    forms = messages.plural_forms(noun, locale=locale)
    if not forms:
        return noun
    category = "other" if count is None else messages.plural_category(count, locale=locale)
    return forms.get(category) or forms.get("other") or noun


def _as_count(count: int | str) -> int | None:
    """选类别用的整数；拿不准就返回 `None`（调用方按「非 1」处理）。

    工具结果是模型/外部工具产的 JSON，`data.get("characters", 0)` 可能是 `"7"`
    甚至 `None`。字面量原样渲染这条不变，但数字字符串
    必须能选到单数栏——`"1" == 1` 在 Python 里是假，不归一的话 `1 chars` 这个
    正要被消灭的写法会从 JSON 那一侧漏回来。
    """
    if isinstance(count, int):
        return count
    if isinstance(count, str) and count.isdigit():
        return int(count)
    return None


def count_phrase(count: int | str, noun: str | None = None, *, grouped: bool = False, locale: str | None = None) -> str:
    """计数短语的唯一生成点：`3 files` / `1 file` / `3`（`noun=None`）。

    `noun` 是**目录键**而不是显示串，词形由 `messages` 按 locale 的复数类别选。
    全 TUI 的「数字 + 名词」都走这里（不变量 11）；`key=value` 与带单位符号的
    读数（`87s`、`1234ms`、`n=5`）不是计数短语，不走这里。

    `grouped=True` 给千位分隔（子代理成本条的 token 数）。分隔只在计数读得出
    数时施加——`f"{count:,}"` 对字符串会抛 `ValueError`，而 `grouped` 的调用方
    与其他调用方一样可能拿到 provider JSON 里的值；读不出数的东西本来也没有
    千位可分。按 locale 变化的数字分隔符在 i18n 契约的范围之外（见
    doc/tui_contract.md § i18n 契约），所以这里恒用 `,`。
    """
    resolved = _as_count(count)
    number = f"{resolved:,}" if grouped and resolved is not None else f"{count}"
    if not noun:
        return number
    return f"{number} {_plural_form(noun, resolved, locale=locale)}"


# Read-only tally chip routing: display label → (action key, operand noun key).
# The 2b summary reads as what was done (`Read 3 files`, `Search 1 pattern`,
# `Ran GitLog 2 commands`) rather than a bare tool count. Two tools can share an
# action (every git_* subcommand runs) and two actions can share a noun (Read
# and FileInfo both operate on files), which is why this is a routing table and
# the word forms themselves live in the catalog.
_READ_ONLY_TALLY = {
    "Read": ("read", "file"),
    # Not a display label: the tally key `read_batch` gives an image read.
    "ReadImage": ("read", "image"),
    "FileInfo": ("inspect", "file"),
    "List": ("list", "dir"),
    "Find": ("find", "glob"),
    "Search": ("search", "pattern"),
    "Skill": ("load", "skill"),
    "WritePlan": ("write_plan", "time"),
    "UpdatePlan": ("update_plan", "time"),
}

#: git_* subcommands keep their distinct display label and take the generic run
#: action, so `Ran GitLog 2 commands` still names the subcommand.
_GIT_TALLY = ("run", "command")


def read_only_tally_noun_key(label: str) -> str | None:
    """Operand noun key for a 2b tally chip; `None` for an unmapped label.

    `"Read"` → `"file"`, `"GitLog"` → `"command"`. An external read-only tool
    with no known operand gets `None` and the chip shows a bare count.
    """
    entry = _READ_ONLY_TALLY.get(label)
    if entry is not None:
        return entry[1]
    return _GIT_TALLY[1] if label.startswith("Git") else None


def read_only_tally_verb(label: str, *, past: bool) -> str:
    """Tensed leading phrase for a 2b tally chip.

    `("Read", past=False)` → `"Reading"`, `("Read", past=True)` → `"Read"`,
    `("GitLog", past=True)` → `"Ran GitLog"`. Unknown labels (external read-only
    tools) fall back to the label verbatim. The live overlay shows the present
    participle while a read burst runs; the committed 2b line shows the past
    tense once it lands.
    """
    entry = _READ_ONLY_TALLY.get(label)
    if entry is None and not label.startswith("Git"):
        return label
    action = (entry or _GIT_TALLY)[0]
    forms = messages.tense_forms(action)
    if forms is None:
        return label
    verb = forms[1] if past else forms[0]
    return verb if entry is not None else f"{verb} {label}"


# How many of a read burst's latest ops the live region shows in detail. Shared
# so the two surfaces that show one cannot drift apart: the main agent's own
# read overlay (tally + these, + "+N more") and an exploration's live box (head
# + these), which renders a sub-run's reads in the very same grammar. Two is
# what makes the region say "still reading, here" without turning a long burst
# into a wall — the running total lives in the line above either way.
READ_BATCH_RECENT_OPS = 2


def omitted_more_note(count: int, *, noun: str = "line", locale: str | None = None) -> str:
    """截断预览的「下方还有多少没显示」脚注：`… 3 more lines` / `… 1 more line`。

    每个「头行 + 截断正文 + 省略脚注」块都在正文尾部（或行内）挂这一句，
    名词随被截的东西变（行 / diff 行 / 搜索结果 / 匹配项），`noun` 是目录键。
    文案在这里成句，调用方只负责它的样式与位置——块语法与文案分属两层。
    """
    return messages.text(
        "layout.omitted.more",
        locale=locale,
        ellipsis=ELLIPSIS,
        count=count,
        noun=_plural_form(noun, _as_count(count), locale=locale),
    )


def omitted_earlier_note(count: int, *, locale: str | None = None) -> str:
    """从尾部读时的「上方已丢弃」脚注：`… 3 earlier lines omitted`。

    与 `omitted_more_note` 反向——失败命令的输出与运行中的输出窗口都从尾部
    保留，被丢的在上方，脚注也就领在前面。两族措辞按方向对称，各自都带精确
    计数（D19）：流式窗口曾经报的无计数变体已消亡，它的滚动窗口一直在数被
    丢弃的行，只是没把数报出来。本函数不像 `omitted_more_note` 那样取
    `noun`——两个消费点都只丢行。
    """
    return messages.text(
        "layout.omitted.earlier",
        locale=locale,
        ellipsis=ELLIPSIS,
        count=count,
        noun=_plural_form("line", _as_count(count), locale=locale),
    )


def format_duration(ms: int, *, locale: str | None = None) -> str:
    """时长展示的单一策略（D16 整秒制）：`0s` / `Nms` / `Ns` / `Nm Ns`。

    亚秒只在不足 1s 时以毫秒呈现；其余整秒截断，60s 起进分钟。turn 级表面
    （spinner、turn 完成标记、subagent 成本行）按整秒喂入以保持秒级粒度，
    工具脚注与 /stats 按原始毫秒喂入——粒度由调用方数据决定，格式策略只有
    这一份。`locale` 是 i18n 接口预留（来源见 D12），当前不参与分支。
    """
    del locale
    if ms <= 0:
        return "0s"
    if ms < 1000:
        return f"{ms}ms"
    total = ms // 1000
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m {total % 60}s"


def format_byte_size(size_bytes: int, *, locale: str | None = None) -> str:
    """字节大小展示的单一策略：`512 B` / `2.0 KB` / `1.5 MB`。

    1024 进制、KB 起一位小数。与 D16 的时长策略同族：算法住 layout 层，
    调用方只喂原始字节数。`locale` 是 i18n 接口预留（来源见 D12），当前
    不参与分支。
    """
    del locale
    if size_bytes < 1024:
        return f"{size_bytes} B"
    value = size_bytes / 1024
    for unit in ("KB", "MB", "GB"):
        if value < 1024:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_turn_duration(seconds: float, *, locale: str | None = None) -> str:
    """turn 级表面（spinner、turn 标记、面板行、subagent 成本）的整秒喂入口。

    D16 的「turn 级按整秒喂入」约定收拢在这一处：秒源直接传秒，毫秒源先除以
    1000。新的 turn 级表面一律走这里，避免调用点手写取整而静默漏出毫秒档。
    """
    return format_duration(int(seconds) * 1000, locale=locale)

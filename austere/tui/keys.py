"""键位名与绑定的唯一来源（doc/tui_unification.md 阶段 10，D22/D23）。

与 `theme.py` 平级的 token 层：渲染期解析、按 key 取值、进程启动即确定。
它不进 `messages/`，因为键位名是**标识符的展示形式**而不是句子——同 D13 对
工具显示名的判据。提示条目在目录里以具名占位符引用这里的值（`{esc}`），
和目录既有的 `{ellipsis}` 注入是同一模式。

排版约定（D22 已裁决）：Title case + `+` 连接修饰键 + 裸箭头对。
`Esc` / `Enter` / `Ctrl+J` / `Shift+Tab` / `Alt+V`、`↑↓` / `←→`——不写
`esc`、不写 `←/→`。

`KEY_BINDINGS` 是同一个名字在 prompt_toolkit 侧的**按键序列**，用来把「提示
里写了什么」与「实际绑了什么」钉在一起（不变量 13）：一个名字可以对应多条
序列（`↑↓` 是两个单键），一条序列也可以有多个键（`Alt+V` 编码为 Escape,V）。
守卫在 `tests/tui/test_tui_structure.py`，归一化用 prompt_toolkit 自己的
`KeyBindings.add`，所以本模块不 import prompt_toolkit。
"""

from __future__ import annotations

#: 「这几个键任选其一」的连接符（`Alt+V / Ctrl+V`、`1-5 / Enter`）。是排版约定
#: 不是词条，和 `LABEL_SEP` 同性质——但它归这里而不是 `layout/text.py`，因为它
#: 只连接键位写法。
KEY_ALTERNATIVE_SEP = " / "


def digit_range(count: int) -> str:
    """数字快选的键位写法：`1-5`。

    是**规则**不是词条：范围随可选行数变——`/help` 写满档 `1-9`，选单按当前页
    实际有多少行缩。两个消费点共用这一处，写法就不会分叉。
    """
    return f"1-{max(1, count)}"


KEY_NAMES: dict[str, str] = {
    "esc": "Esc",
    # 双击 Esc 开 /rollback：两次按键之间是空格，不是 `+`——`+` 表示同时按下。
    "esc_esc": "Esc Esc",
    "enter": "Enter",
    "space": "Space",
    "shift_tab": "Shift+Tab",
    "ctrl_c": "Ctrl+C",
    "ctrl_d": "Ctrl+D",
    "ctrl_j": "Ctrl+J",
    "ctrl_l": "Ctrl+L",
    "ctrl_v": "Ctrl+V",
    "alt_v": "Alt+V",
    "down": "↓",
    "up_down": "↑↓",
    "left_right": "←→",
    # 面板里杀掉选中任务的字母键。小写是键帽本身的写法，不受 Title case 约束。
    "kill": "x",
    # 共享导航约定的两条（阶段 10，I1）：三个无文本缓冲的列表控件都认。它们
    # 不出现在任何控件自己的图例里（那几行要跟 context 量表抢列），所以
    # `/help` 的键位节是它们唯一的可发现处——少了这两条，本阶段的主要交付物
    # 对用户就是不可见的。
    "vim": "h j k l",
    "digits": digit_range(9),
}

KEY_BINDINGS: dict[str, tuple[tuple[str, ...], ...]] = {
    "esc": (("escape",),),
    "esc_esc": (("escape", "escape"),),
    "enter": (("enter",),),
    "space": ((" ",),),
    "shift_tab": (("s-tab",),),
    "ctrl_c": (("c-c",),),
    "ctrl_d": (("c-d",),),
    "ctrl_j": (("c-j",),),
    "ctrl_l": (("c-l",),),
    "ctrl_v": (("c-v",),),
    # Alt+V 在 VT 与原生 Win32 输入里都编码为 Escape,V（见 controls/input_keys）。
    "alt_v": (("escape", "v"),),
    "down": (("down",),),
    "up_down": (("up",), ("down",)),
    "left_right": (("left",), ("right",)),
    "kill": (("x",),),
    "vim": (("h",), ("j",), ("k",), ("l",)),
    "digits": tuple((str(digit),) for digit in range(1, 10)),
}


def key(name: str) -> str:
    """按名字取键位的显示写法。

    未知名字直接抛——键位名是标识符，写错了应当在测试里立刻现形，而不是像
    缺 key 的文案那样降级回退成占位符上屏。
    """
    try:
        return KEY_NAMES[name]
    except KeyError:
        raise KeyError(f"unknown key name: {name!r}") from None


def key_syntax(*names: str, sep: str = KEY_ALTERNATIVE_SEP) -> str:
    """把多个键位名连成一列写法，供 /help 的键位分节与 banner 拼接使用。"""
    return sep.join(key(name) for name in names)


def hint_tokens() -> dict[str, str]:
    """`messages.hint()` 注入进条目的全部键位 token。

    键位名之外还有 `key_alt_sep`：横幅的 `{alt_v}{key_alt_sep}{ctrl_v}` 与
    `/help` 左列的 `key_syntax("alt_v", "ctrl_v")` 表达的是同一个「任选其一」
    关系，让它们共用一个常量，两处才不会漂成 `Alt+V/Ctrl+V` 与
    `Alt+V / Ctrl+V` 两种写法（那正是 I2 那一族）。
    """
    return {**KEY_NAMES, "key_alt_sep": KEY_ALTERNATIVE_SEP}

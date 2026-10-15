"""键位名与绑定的唯一来源（D22/D23，见 doc/tui_contract.md 的裁决表）。

与 `theme.py` 平级的 token 层：渲染期解析、按 key 取值、进程启动即确定。
它不进 `messages/`，因为键位名是**标识符的展示形式**而不是句子——同 D13 对
工具显示名的判据。提示条目在目录里以具名占位符引用这里的值（`{esc}`），
和目录既有的 `{ellipsis}` 注入是同一模式。

排版约定（D22 定 Title case，D34 改判全小写）：小写 + `+` 连接修饰键 + 裸箭头
对。`esc` / `enter` / `ctrl+j` / `shift+tab` / `alt+v`、`↑↓` / `←→`——不写
`Esc`、不写 `←/→`。小写与键帽实际印的字无关，取的是「键位名与它周围的提示
正文、`/help` 的命令写法同一档」——`ctrl+j newline` 一行里不再有两种大小写。

`KEY_BINDINGS` 是同一个名字在 prompt_toolkit 侧的**按键序列**，用来把「提示
里写了什么」与「实际绑了什么」钉在一起（不变量 13）：一个名字可以对应多条
序列（`↑↓` 是两个单键），一条序列也可以有多个键（`Alt+V` 编码为 Escape,V）。
守卫在 `tests/tui/test_tui_structure.py`，归一化用 prompt_toolkit 自己的
`KeyBindings.add`，所以本模块不 import prompt_toolkit。
"""

from __future__ import annotations

from austere.tui.theme import GLYPHS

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


# Wire encodings normalized to ControlM by input_compat; there is no "s-enter".
SHIFT_ENTER_SEQUENCES = ("\x1b[27;2;13~", "\x1b[13;2u")


KEY_NAMES: dict[str, str] = {
    "esc": "esc",
    # 双击 esc 开 /rollback：两次按键之间是空格，不是 `+`——`+` 表示同时按下。
    "esc_esc": "esc esc",
    "enter": "enter",
    "shift_enter": "shift+enter",
    "space": "space",
    "shift_tab": "shift+tab",
    "ctrl_c": "ctrl+c",
    "ctrl_d": "ctrl+d",
    "ctrl_j": "ctrl+j",
    "ctrl_l": "ctrl+l",
    "ctrl_o": "ctrl+o",
    "ctrl_v": "ctrl+v",
    "page_up": "pageup",
    "page_down": "pagedown",
    "ctrl_page_up": "ctrl+pageup",
    "ctrl_page_down": "ctrl+pagedown",
    "ctrl_home": "ctrl+home",
    "ctrl_end": "ctrl+end",
    "alt_v": "alt+v",
    "down": GLYPHS["arrow_down"],
    "up_down": f"↑{GLYPHS['arrow_down']}",
    "left_right": "←→",
    # 面板的层级导航（D55）：← 返回一层，→ 打开详情，tab 切换分组。
    "left": "←",
    "right": "→",
    "tab": "tab",
    # 面板里杀掉选中任务的字母键。
    "kill": "x",
    # 共享导航约定的两条（D7）：三个无文本缓冲的列表控件都认。它们不出现在
    # 任何控件自己的图例里（那几行要跟 context 量表抢列），所以 `/help` 的
    # 键位节是它们唯一的可发现处——少了这两条，这套约定对用户就是不可见的。
    "vim": "h j k l",
    "digits": digit_range(9),
}

KEY_BINDINGS: dict[str, tuple[tuple[str, ...], ...]] = {
    "esc": (("escape",),),
    "esc_esc": (("escape", "escape"),),
    "enter": (("enter",),),
    # input_keys additionally filters the wire data / native modifier marker.
    "shift_enter": (("enter",),),
    "space": ((" ",),),
    "shift_tab": (("s-tab",),),
    "ctrl_c": (("c-c",),),
    "ctrl_d": (("c-d",),),
    "ctrl_j": (("c-j",),),
    "ctrl_l": (("c-l",),),
    "ctrl_o": (("c-o",),),
    "ctrl_v": (("c-v",),),
    "page_up": (("pageup",),),
    "page_down": (("pagedown",),),
    "ctrl_page_up": (("c-pageup",),),
    "ctrl_page_down": (("c-pagedown",),),
    "ctrl_home": (("c-home",),),
    "ctrl_end": (("c-end",),),
    # Alt+V 在 VT 与原生 Win32 输入里都编码为 Escape,V（见 controls/input_keys）。
    "alt_v": (("escape", "v"),),
    "down": (("down",),),
    "up_down": (("up",), ("down",)),
    "left_right": (("left",), ("right",)),
    "left": (("left",),),
    "right": (("right",),),
    "tab": (("tab",),),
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
    `Alt+V / Ctrl+V` 两种写法——排版分歧正是这里要消灭的东西。
    """
    return {**KEY_NAMES, "key_alt_sep": KEY_ALTERNATIVE_SEP}

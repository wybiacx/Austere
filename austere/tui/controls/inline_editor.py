"""内联自由文本编辑器的文本模型（doc/tui_unification.md 阶段 11，I3/D26）。

wizard 的自定义答案行不是 `BufferControl`——整个向导是一个
`FormattedTextControl`，`buffer_has_focus` 因此恒为 False，prompt_toolkit 的
默认编辑表被 `key_binding/defaults.py` 整张挡在门外。这里补的不是那张表本身，
而是它底下的**文本模型**：光标该跳到哪、一次删除吃掉哪一段，一律问
`Document`，与主输入框走的是同一套 `named_commands` 语义（不变量 3——词边界
不写第二份实现）。

按键绑定住在 `controls/wizard.py`；本模块只 import `Document`，不碰 Application
与键位，因此可以脱离运行中的 app 直接单测。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from prompt_toolkit.document import Document

#: 粘贴时折成空格的空白：自定义答案是单行字段，换行留在里面会凭空多出一条
#: 视觉行，而行数记账与滚动锚点都按「自定义行占一行」算。
_PASTE_WHITESPACE = re.compile(r"[\r\n\t\v\f]+")


@dataclass(frozen=True)
class PasteResult:
    """一次粘贴为放进单行而做的改写，两种分开报。

    合成一个布尔会让调用方把「折成空格」与「丢掉字符」说成同一句话——前者内容
    还在，后者内容没了，对着一段被删掉的控制字符说「已折成空格」是在骗人。
    """

    collapsed: bool = False  # 换行 / 制表折成了空格
    stripped: bool = False  # 有字符被丢弃


@dataclass
class InlineEditor:
    """一段可编辑文本 + 一个光标位置（按码点计，与渲染层的切片一致）。"""

    text: str = ""
    cursor: int = 0

    # ── 生命周期 ──────────────────────────────────────────────────────────
    def reset(self, text: str) -> None:
        """装入一段文本并把光标放到末尾（打开编辑器时的入口）。"""
        self.text = text
        self.cursor = len(text)

    @property
    def document(self) -> Document:
        return Document(self.text, self.cursor)

    # ── 移动 ──────────────────────────────────────────────────────────────
    def move_char(self, delta: int) -> None:
        self.cursor = max(0, min(len(self.text), self.cursor + delta))

    def move_word_left(self) -> None:
        self.cursor += self.document.find_previous_word_beginning() or 0

    def move_word_right(self) -> None:
        self.cursor += self.document.find_next_word_ending() or 0

    def move_line_start(self) -> None:
        self.cursor += self.document.get_start_of_line_position()

    def move_line_end(self) -> None:
        self.cursor += self.document.get_end_of_line_position()

    # ── 删除 ──────────────────────────────────────────────────────────────
    def delete_before_cursor(self, count: int = 1) -> None:
        count = min(max(0, count), self.cursor)
        if count:
            self.text = self.text[: self.cursor - count] + self.text[self.cursor :]
            self.cursor -= count

    def delete_after_cursor(self, count: int = 1) -> None:
        count = min(max(0, count), len(self.text) - self.cursor)
        if count:
            self.text = self.text[: self.cursor] + self.text[self.cursor + count :]

    def delete_word_before(self, *, whitespace_only: bool = False) -> None:
        """`Alt+Backspace`（词）与 `Ctrl+W`（空白分词）共用一处。

        `find_start_of_previous_word` 返回 None 表示光标前只剩空白——按
        `unix-word-rubout` 的既有兜底删到开头，而不是什么都不做。
        """
        offset = self.document.find_start_of_previous_word(WORD=whitespace_only)
        if offset is None:
            offset = -self.cursor
        self.delete_before_cursor(count=-offset)

    def delete_word_after(self) -> None:
        self.delete_after_cursor(count=self.document.find_next_word_ending() or 0)

    def kill_to_line_end(self) -> None:
        self.delete_after_cursor(count=self.document.get_end_of_line_position())

    def kill_to_line_start(self) -> None:
        self.delete_before_cursor(count=-self.document.get_start_of_line_position())

    # ── 插入 ──────────────────────────────────────────────────────────────
    def insert(self, data: str) -> None:
        self.text = self.text[: self.cursor] + data + self.text[self.cursor :]
        self.cursor += len(data)

    def insert_paste(self, data: str) -> PasteResult:
        """插入一段粘贴文本；报告为放进单行而做的改写。

        换行与制表符折成一个空格（内容不丢、布局不破），其余不可打印字符丢弃。
        任何一项为真时调用方必须给出提示：静默改写与 I3 原本那个静默丢弃
        （`event.data.isprintable()` 对整段求值，一个 `\\n` 就废掉整次粘贴）
        是同一类沉默。
        """
        folded = _PASTE_WHITESPACE.sub(" ", data)
        cleaned = "".join(char for char in folded if char.isprintable())
        if cleaned:
            self.insert(cleaned)
        return PasteResult(collapsed=folded != data, stripped=cleaned != folded)

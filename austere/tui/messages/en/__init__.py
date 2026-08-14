"""默认 locale（英语）：词形数据 + 用户可见文案条目。

一个 locale 是一个**包**，不是一个文件——`wordforms.py` 存复数/时态这类语法
形态，`catalog.py` 存整句条目，两者是两个被读取的理由（不变量 14）。加第二种
语言就是照这个形状再加一个包，并在 `messages/_LOCALES` 里加一行。

本模块只做再导出：`messages/__init__.py` 的访问器按属性名取表
（`PLURALS` / `TENSES` / `MESSAGES` / `plural_category`），locale 模块的契约是
**全部可选**——缺哪一项就退回默认 locale 的那一项。
"""

from __future__ import annotations

from austere.tui.messages.en.catalog import MESSAGES
from austere.tui.messages.en.wordforms import PLURALS, TENSES, plural_category

__all__ = [
    "MESSAGES",
    "PLURALS",
    "TENSES",
    "plural_category",
]

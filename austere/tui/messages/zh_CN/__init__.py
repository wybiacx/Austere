"""`zh-CN`：第一份**部分**翻译的 locale（doc/tui_unification.md 阶段 11B，D5/D25）。

只有 `catalog.py` 一个模块，没有 `wordforms.py`——复数与时态的词形数据、以及
`plural_category` 规则全部缺席，按 locale 模块「全部可选」的契约逐项退回默认
locale。这不是偷懒而是本包存在的一半理由：9C 登记的遗留风险是「接口在只有一份
目录的条件下被设计成事实上的常量表」，一份真实的、只翻了一部分的 locale 是唯一
能证伪它的东西。

条目本身也只覆盖 wizard 那一批（阶段 9C 按 D5 逐字节搬进默认目录的中文），阶段
11A 新增的粘贴提示刻意没翻——那几条会走逐 key 回退拿英文，回退路径因此在一份
真实 locale 上被走通，而不是只在测试的假 locale 上。

包名带下划线、注册名带连字符（`messages/__init__.py` 的 `_LOCALES`）：前者是
Python 标识符，后者是 BCP 47 的写法。
"""

from __future__ import annotations

from austere.tui.messages.zh_CN.catalog import MESSAGES

__all__ = ["MESSAGES"]

"""样式断言辅助：把 PALETTE token 渲染成 truecolor 前景 SGR 前缀。

供 `Console.export_text(styles=True)` 的输出断言使用——按 AGENTS.md 的
共享辅助口径，两个及以上测试文件消费时从测试文件内移入本目录。
"""

from __future__ import annotations

from rich.color import Color

from austere.tui.theme import PALETTE


def fg_sgr(token: str) -> str:
    red, green, blue = Color.parse(PALETTE[token]).get_truecolor()
    return f"\x1b[38;2;{red};{green};{blue}m"

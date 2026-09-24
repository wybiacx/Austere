"""样式断言辅助：解析最终渲染 span，以及 PALETTE token 的 truecolor SGR。

供 `Console.export_text(styles=True)` 的输出断言使用——按 AGENTS.md 的
共享辅助口径，两个及以上测试文件消费时从测试文件内移入本目录。
"""

from __future__ import annotations

from rich.color import Color
from rich.console import Console, RenderableType
from rich.style import Style

from austere.tui.theme import PALETTE


def fg_sgr(token: str) -> str:
    red, green, blue = Color.parse(PALETTE[token]).get_truecolor()
    return f"\x1b[38;2;{red};{green};{blue}m"


def rendered_spans(console: Console, renderable: RenderableType) -> list[tuple[str, Style]]:
    lines = console.render_lines(renderable, console.options, pad=False)
    return [(segment.text, segment.style or Style()) for line in lines for segment in line if segment.text.strip()]

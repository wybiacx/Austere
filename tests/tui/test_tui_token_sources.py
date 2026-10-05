"""纯渲染包必须保持无终端输出服务依赖。"""

from __future__ import annotations

from tests.helpers.tui_source import (
    PREFIX as _PREFIX,
)
from tests.helpers.tui_source import (
    tui_imports,
    tui_modules,
)

_PURE_RENDERABLE_PACKAGES = ("blocks", "layout", "markdown", "messages", "tools")
_CONSOLE_SERVICES = (f"{_PREFIX}.console", f"{_PREFIX}.display")


def test_pure_renderable_packages_do_not_import_the_console_services():
    # 今天零违规，写下即成立的棘轮。它守的是「这些包可以被单测直接调用、被任何
    # 前端复用」这件事：一旦 `tools/renderers/*` 开始 `get_console().print(...)`，
    # 块就不再是值，测试要装 console 替身才能跑，而 D10 的「屏是查询面板 /
    # transcript 是事件流」两套语法也就没有共同的原语层了。
    offenders = []
    for module, (_path, tree) in tui_modules().items():
        parts = module[len(_PREFIX) + 1 :].split(".")
        if not parts or parts[0] not in _PURE_RENDERABLE_PACKAGES:
            continue
        for target, _names, lineno in tui_imports(tree, nested=False):
            if target in _CONSOLE_SERVICES:
                offenders.append(f"{module}:{lineno} imports {target}")
    assert offenders == [], f"pure renderable packages must stay printer-free: {offenders}"

"""供 TUI 依赖与文案引用测试使用的 AST 取数助手。"""

from __future__ import annotations

import ast
from pathlib import Path

import austere.tui

TUI_ROOT = Path(austere.tui.__file__).parent
PREFIX = "austere.tui"
MESSAGES_PACKAGE = f"{PREFIX}.messages"


def tui_modules() -> dict[str, tuple[Path, ast.Module]]:
    """`{模块名: (源文件, AST)}`，`__init__.py` 归到包名。

    带上路径是因为「同包」这个判据要按**目录**比，不能按点名比：
    `austere.tui.adapter` 与 `austere.tui.screens` 的点名父级都是 `austere.tui`，
    但前者是 `tui/adapter.py`、后者是 `tui/screens/__init__.py`——中间隔着一层
    包边界。
    """
    modules: dict[str, tuple[Path, ast.Module]] = {}
    for path in sorted(TUI_ROOT.rglob("*.py")):
        parts = path.relative_to(TUI_ROOT).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join((PREFIX, *parts))
        modules[name] = (path, ast.parse(path.read_text(encoding="utf-8")))
    return modules


def in_messages_package(module: str) -> bool:
    return module == MESSAGES_PACKAGE or module.startswith(f"{MESSAGES_PACKAGE}.")


def render_modules() -> dict[str, tuple[Path, ast.Module]]:
    """渲染层 = `austere/tui` 减去目录自己（目录必须写得出它存的那些句子）。"""
    return {name: entry for name, entry in tui_modules().items() if not in_messages_package(name)}


def tui_imports(tree: ast.Module, *, nested: bool) -> list[tuple[str, list[str], int]]:
    """本模块对 `austere.tui.*` 的 import：`(目标模块, 导入名, 行号)`。

    `nested=False` 取模块级，`nested=True` 取函数/方法体内的。两种语句形式都
    收：`from x import y` 与 `import x`——后者正是 Python 自己容得下的环形式
    （被导入模块只在调用期才解名），静态图必须自己认出来。
    """
    found: list[tuple[str, list[str], int]] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.depth = 0

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.depth += 1
            self.generic_visit(node)
            self.depth -= 1

        visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if node.module and node.module.startswith(PREFIX) and bool(self.depth) is nested:
                found.append((node.module, [alias.name for alias in node.names], node.lineno))
            self.generic_visit(node)

        def visit_Import(self, node: ast.Import) -> None:
            if bool(self.depth) is nested:
                found.extend((alias.name, [], node.lineno) for alias in node.names if alias.name.startswith(PREFIX))
            self.generic_visit(node)

    Visitor().visit(tree)
    return found

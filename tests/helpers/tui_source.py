"""对 `austere/tui/` 源码做 AST 走查的共享设施。

`tests/tui/test_tui_structure.py`（依赖方向、状态归属、文案与键位）与
`tests/tui/test_tui_token_sources.py`（token 单点与单一实现）两个守卫文件都要
先把整棵树解析成 AST 再问同样的几个问题：谁 import 了谁、哪些字符串是 docstring、
一条 f-string 还原出来长什么样。按 `doc/test_suite_migration.md` 的共享助手政策
（两个以上文件消费才搬进 `tests/helpers/`），它们住在这里。

这里只提供**取数**，不做任何断言——每条不变量该怎么判、豁免为什么成立，属于它
自己那个守卫文件的正文。
"""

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


def documentation_strings(tree: ast.Module) -> set[int]:
    """docstring 与「赋值后的裸字符串」属性文档（`layout/rules.py` 有一处）。"""
    found: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and body:
            statements = body
        elif isinstance(node, (ast.If, ast.For, ast.While, ast.With, ast.Try)):
            statements = getattr(node, "body", [])
        else:
            continue
        for statement in statements:
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
                if isinstance(statement.value.value, str):
                    found.add(id(statement.value))
    return found


def raised_strings(tree: ast.Module) -> set[int]:
    """`raise` 里的异常消息：面向开发者的不变量陈述，不进渲染路径。"""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise):
            for child in ast.walk(node):
                if isinstance(child, (ast.Constant, ast.JoinedStr)):
                    found.add(id(child))
    return found


def fstring_text(node: ast.JoinedStr) -> str:
    """f-string 还原成一条可判读的文本，插值段写成 `{}`。"""
    parts = []
    for value in node.values:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            parts.append(value.value)
        else:
            parts.append("{}")
    return "".join(parts)

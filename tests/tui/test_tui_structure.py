"""结构守卫 — `austere/tui/` 的依赖方向与状态归属（doc/tui_unification.md 阶段 9）。

守的是三条设计不变量里可自动化的部分：

- 不变量 4「依赖单向无环」：模块级 import 图无环，且不存在为破环而写的函数内
  import（`events` ↔ `screens` 曾靠 4 处延迟 import 藏着一条环边）。
- 不变量 5「无跨模块私有名导入」：跨包使用的名字必须是属主包的公开 API。测试
  可以读内部符号，但只能从属主模块直接取，不能靠包门面再导出。
- 不变量 6「状态归属对象」：事件流的可变状态住在 `EventStreamState` 里，模块级
  只留一个持有者。

阶段 12「补齐不变量 meta-test」在此文件上扩展。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import austere.tui
from austere.tui.events import EventStreamState, _ReadOnlyToolCall, get_event_stream_state

_TUI_ROOT = Path(austere.tui.__file__).parent
_PREFIX = "austere.tui"


def _modules() -> dict[str, tuple[Path, ast.Module]]:
    """`{模块名: (源文件, AST)}`，`__init__.py` 归到包名。

    带上路径是因为「同包」这个判据要按**目录**比，不能按点名比：
    `austere.tui.events` 与 `austere.tui.screens` 的点名父级都是 `austere.tui`，
    但前者是 `tui/events.py`、后者是 `tui/screens/__init__.py`——中间隔着一层
    包边界。
    """
    modules: dict[str, tuple[Path, ast.Module]] = {}
    for path in sorted(_TUI_ROOT.rglob("*.py")):
        parts = path.relative_to(_TUI_ROOT).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        name = ".".join((_PREFIX, *parts))
        modules[name] = (path, ast.parse(path.read_text(encoding="utf-8")))
    return modules


def _imports(tree: ast.Module, *, nested: bool) -> list[tuple[str, list[str], int]]:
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
            if node.module and node.module.startswith(_PREFIX) and bool(self.depth) is nested:
                found.append((node.module, [alias.name for alias in node.names], node.lineno))
            self.generic_visit(node)

        def visit_Import(self, node: ast.Import) -> None:
            if bool(self.depth) is nested:
                found.extend((alias.name, [], node.lineno) for alias in node.names if alias.name.startswith(_PREFIX))
            self.generic_visit(node)

    Visitor().visit(tree)
    return found


def test_no_function_level_tui_imports():
    # 函数内 import 是环的藏身处：它让依赖在运行期才成立，静态图上看不见。
    offenders = [
        f"{module}:{lineno} -> {target}"
        for module, (_path, tree) in _modules().items()
        for target, _names, lineno in _imports(tree, nested=True)
    ]
    assert offenders == [], f"function-level austere.tui imports (break the cycle instead): {offenders}"


def test_module_level_import_graph_is_acyclic():
    modules = _modules()
    graph = {
        name: {target for target, _names, _lineno in _imports(tree, nested=False) if target != name}
        for name, (_path, tree) in modules.items()
    }
    # 包门面 import 自己的子模块是正常的树边；这里只找跨模块的真环。
    state: dict[str, int] = {}
    cycles: list[list[str]] = []

    def walk(node: str, stack: list[str]) -> None:
        if state.get(node) == 1:
            cycles.append(stack[stack.index(node) :] + [node])
            return
        if state.get(node) == 2:
            return
        state[node] = 1
        stack.append(node)
        for target in sorted(graph.get(node, ())):
            if target in graph:
                walk(target, stack)
        stack.pop()
        state[node] = 2

    for node in sorted(graph):
        walk(node, [])

    assert cycles == [], f"import cycles in austere/tui: {[' -> '.join(cycle) for cycle in cycles]}"


def test_no_cross_package_private_name_imports():
    # 包内（同一目录）互相读私有名是内部实现细节：兄弟模块本来就一起被读、
    # 一起被改。跨包就必须走公开 API，否则包门面等于没有边界——门面自己把
    # 子模块的私有名再导出也拦不住，因为**消费方**那一侧会撞上这条守卫。
    modules = _modules()
    offenders = []
    for module, (path, tree) in modules.items():
        for target, names, lineno in _imports(tree, nested=False):
            target_entry = modules.get(target)
            if target_entry is not None and target_entry[0].parent == path.parent:
                continue
            offenders.extend(f"{module}:{lineno} imports {target}.{name}" for name in names if name.startswith("_"))
    assert offenders == [], f"cross-package private imports (promote them to public API): {offenders}"


# 可变容器的构造写法：字面量之外，`dict()` 这类调用同样是可变全局的入口，
# 只认字面量的话换个写法就能绕过去。
_MUTABLE_FACTORIES = frozenset({"list", "dict", "set", "defaultdict", "deque", "Counter", "EventStreamState"})


def test_event_stream_state_lives_on_the_state_object():
    # 事件流的可变状态只允许有一个模块级持有者；其余可变全局会在 9D 拆包时
    # 变成跨模块全局（读写点散到六个文件）。
    _path, tree = _modules()[f"{_PREFIX}.events"]
    mutable = []
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = node.value
        is_literal = isinstance(value, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp))
        is_factory = isinstance(value, ast.Call) and getattr(value.func, "id", "") in _MUTABLE_FACTORIES
        for target in targets:
            if isinstance(target, ast.Name) and (is_literal or is_factory):
                mutable.append(target.id)

    # 排序比较：这条不变量管的是「有哪些」，不是「先写哪个」。
    assert sorted(mutable) == ["_HANDLERS", "_STATE"], f"unexpected module-level mutable state in events.py: {mutable}"
    assert isinstance(get_event_stream_state(), EventStreamState)
    assert get_event_stream_state() is get_event_stream_state()


@pytest.fixture
def scratch_stream_state():
    """借用进程级状态对象并在退出时原样放回。

    `last_done_word` 按设计不被 `reset_event_stream_v2` 清除（conftest 的
    autouse 复位走的正是它），所以断言失败时手写的收尾行不会执行，值会漏进
    下一个测试。
    """
    state = get_event_stream_state()
    saved = state.last_done_word
    try:
        yield state
    finally:
        state.last_done_word = saved
        state.reset_turn()


def test_turn_reset_keeps_the_done_word_rotation_memory(scratch_stream_state):
    # last_done_word 故意不进 reset_turn：它的存在就是为了不与上一个 turn 标记
    # 重词，而 turn 边界正是它要跨过去的地方。
    state = scratch_stream_state
    state.read_only_batch.append(_ReadOnlyToolCall(name="read_file", arguments={}, display_arguments={}))
    state.last_done_word = "finished"

    state.reset_turn()

    assert state.read_only_batch == []
    assert state.last_done_word == "finished"

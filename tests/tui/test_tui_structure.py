"""结构守卫 — `austere/tui/` 的依赖方向、状态归属与计数写法
（doc/tui_unification.md 阶段 9 / 9B）。

守的是四条设计不变量里可自动化的部分：

- 不变量 4「依赖单向无环」：模块级 import 图无环，且不存在为破环而写的函数内
  import（`events` ↔ `screens` 曾靠 4 处延迟 import 藏着一条环边）。
- 不变量 5「无跨模块私有名导入」：跨包使用的名字必须是属主包的公开 API。测试
  可以读内部符号，但只能从属主模块直接取，不能靠包门面再导出。
- 不变量 6「状态归属对象」：事件流的可变状态住在 `EventStreamState` 里，整个
  `stream/` 包的模块级只留一个持有者（阶段 9D 拆包后覆盖面由 1 个模块扩到全包）。
- 不变量 11「形态不硬编码」：计数短语只能由 `layout/counting.count_phrase` 生成，
  名词词形只能来自 `austere/tui/messages`——渲染层不得出现第二种复数写法
  （阶段 9B）。

阶段 12「补齐不变量 meta-test」在此文件上扩展。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

import austere.tui
from austere.tui.messages import en
from austere.tui.stream import EventStreamState, get_event_stream_state
from austere.tui.stream.state import _ReadOnlyToolCall

_TUI_ROOT = Path(austere.tui.__file__).parent
_PREFIX = "austere.tui"


def _modules() -> dict[str, tuple[Path, ast.Module]]:
    """`{模块名: (源文件, AST)}`，`__init__.py` 归到包名。

    带上路径是因为「同包」这个判据要按**目录**比，不能按点名比：
    `austere.tui.adapter` 与 `austere.tui.screens` 的点名父级都是 `austere.tui`，
    但前者是 `tui/adapter.py`、后者是 `tui/screens/__init__.py`——中间隔着一层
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
    # 事件流的可变状态只允许有一个模块级持有者。阶段 9D 把 `events.py` 拆成
    # `stream/` 之后，这条断言的覆盖面从 1 个模块扩到整个包——拆包本身正是它要
    # 防的那件事：多一个模块级可变量，进程级全局就变成跨模块全局，读写点散到
    # 十几个文件，且 import 顺序开始有意义。
    mutable = []
    for module, (_path, tree) in _modules().items():
        if module != f"{_PREFIX}.stream" and not module.startswith(f"{_PREFIX}.stream."):
            continue
        for node in tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            is_literal = isinstance(value, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp))
            is_factory = isinstance(value, ast.Call) and getattr(value.func, "id", "") in _MUTABLE_FACTORIES
            for target in targets:
                # `__all__` is the facade's export list, not carried state.
                if isinstance(target, ast.Name) and target.id != "__all__" and (is_literal or is_factory):
                    mutable.append(f"{module}.{target.id}")

    # 排序比较：这条不变量管的是「有哪些」，不是「先写哪个」。
    assert sorted(mutable) == [
        f"{_PREFIX}.stream.dispatch._HANDLERS",
        f"{_PREFIX}.stream.state._STATE",
    ], f"unexpected module-level mutable state in austere/tui/stream: {mutable}"
    assert isinstance(get_event_stream_state(), EventStreamState)
    assert get_event_stream_state() is get_event_stream_state()


# 计数格式化器的入口名。`omitted_more_note` 也收 `noun`，它是脚注那一族的成句点。
_COUNT_CALLS = frozenset({"count_phrase", "omitted_more_note"})

#: 词形规则与词形数据自己的家：它们必须能写出这些词，守卫不看它们。
_WORDFORM_MODULES = (f"{_PREFIX}.layout.counting", f"{_PREFIX}.messages")


def _in_wordform_modules(module: str) -> bool:
    return any(module == owner or module.startswith(f"{owner}.") for owner in _WORDFORM_MODULES)


def _noun_arguments(tree: ast.Module) -> list[tuple[str, int]]:
    """传给计数入口的字面量名词键：`(键, 行号)`。变量实参跳过（静态判不了）。"""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name not in _COUNT_CALLS:
            continue
        candidates = list(node.args[1:2]) + [kw.value for kw in node.keywords if kw.arg == "noun"]
        found.extend(
            (arg.value, arg.lineno)
            for arg in candidates
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        )
    return found


def test_count_phrase_nouns_are_all_in_the_catalog():
    # 目录里没有的键会被 `_plural_form` 原样返回——渲染不崩，但那一处就永远
    # 是单一形态，等于悄悄绕过了不变量 11。静态收齐字面量键是唯一能在改动当场
    # 报红的办法。
    offenders = [
        f"{module}:{lineno} count noun {noun!r}"
        for module, (_path, tree) in _modules().items()
        for noun, lineno in _noun_arguments(tree)
        if noun not in en.PLURALS
    ]
    assert offenders == [], f"count nouns missing from messages.en.PLURALS: {offenders}"


def test_no_bracketed_plural_forms():
    # `line(s)` / `match(es)` 是 T10 的括号式写法：一个字符串同时装单复数，读者
    # 得自己挑。阶段 9B 后它在渲染路径上不该再出现（含 docstring 里的示例——
    # 示例写着旧形态，下一个人就会照抄）。
    pattern = re.compile(r"\((?:s|es)\)")
    offenders = []
    for module, (_path, tree) in _modules().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and pattern.search(node.value):
                offenders.append(f"{module}:{node.lineno}")
    assert offenders == [], f"bracketed plural forms (route them through count_phrase): {sorted(set(offenders))}"


def _fstring_text(node: ast.JoinedStr) -> str:
    """f-string 的粗略还原：字面量段原样，插值段折成 `{}`。"""
    parts = []
    for value in node.values:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            parts.append(value.value)
        else:
            parts.append("{}")
    return "".join(parts)


def test_no_bare_counted_nouns_outside_the_formatter():
    # 「插值 + 空格 + 词形表里的名词」就是手写计数短语——`f"{n} chars"` 这种
    # 「恒复数」写法在 n=1 时读作 `1 chars`，正是本阶段消灭的第五套写法。判据只
    # 认词形表里的词，所以 `n={max_count}`、`{ms}ms`、`+{n} more` 这些 key=value
    # 与单位读数不会误伤。
    vocabulary = {form for forms in en.PLURALS.values() for form in forms.values()}
    pattern = re.compile(r"\}\s*(" + "|".join(sorted(map(re.escape, vocabulary), key=len, reverse=True)) + r")\b")
    offenders = []
    for module, (_path, tree) in _modules().items():
        if _in_wordform_modules(module):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                match = pattern.search(_fstring_text(node))
                if match is not None:
                    offenders.append(f"{module}:{node.lineno} -> {match.group(1)!r}")
    assert offenders == [], f"hand-written count phrases (use count_phrase): {offenders}"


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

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
- 不变量 12「文案在目录里成句」：用户可见的整句住在 `messages/en/catalog.py`，
  渲染层只持有 key；目录里不留没人引用的孤儿条目（阶段 9C）。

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


def test_no_bare_counted_nouns_in_the_catalog():
    # 阶段 9C 把 f-string 搬成了目录里的普通 str，上面那条只扫 `JoinedStr` 的守卫
    # 会从此看不见它们——手写计数短语只要挪进目录就能溜过去。判据同上，扫的是
    # `MESSAGES` 的**值**（`PLURALS`/`TENSES` 仍是词形数据本身，不在此列）。
    vocabulary = {form for forms in en.PLURALS.values() for form in forms.values()}
    pattern = re.compile(r"\}\s*(" + "|".join(sorted(map(re.escape, vocabulary), key=len, reverse=True)) + r")\b")
    offenders = []
    for key, template in en.MESSAGES.items():
        match = pattern.search(template)
        if match is not None:
            offenders.append(f"{key} -> {match.group(1)!r}")
    assert offenders == [], f"hand-written count phrases in the catalog (pass count_phrase in): {offenders}"


# ── 文案目录（阶段 9C，不变量 12） ──────────────────────────────────────────

_MESSAGES_PACKAGE = f"{_PREFIX}.messages"


def _in_messages_package(module: str) -> bool:
    return module == _MESSAGES_PACKAGE or module.startswith(f"{_MESSAGES_PACKAGE}.")


def _render_modules() -> dict[str, tuple[Path, ast.Module]]:
    """渲染层 = `austere/tui` 减去目录自己（目录必须写得出它存的那些句子）。"""
    return {name: entry for name, entry in _modules().items() if not _in_messages_package(name)}


def _fstring_key_pattern(node: ast.JoinedStr) -> re.Pattern[str]:
    """f-string 键 → 两端锚定的模式：字面量段原样，插值段吃一到多个点分节。

    只取静态前缀是不够的——`f"approval.menu.{name}.label"` 的后缀 `.label` 同样
    是写错就上屏的地方。插值段允许含点，因为调用点会传 `plan.approve` 这样的
    多节后缀。
    """
    parts = []
    for value in node.values:
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            parts.append(re.escape(value.value))
        else:
            parts.append(r"[^.]+(?:\.[^.]+)*")
    return re.compile("^" + "".join(parts) + "$")


def _accessor_key_arguments(tree: ast.Module) -> list[tuple[str | None, re.Pattern[str] | None, int]]:
    """`messages.text(...)` 的首实参：`(字面量 key, f-string 模式, 行号)`。

    键有三种写法，守卫认前两种：字面量；f-string（如
    `f"screens.field.{name}"`，编成一条两端锚定的模式）；以及从变量取的键——
    后者只在「一族键存成模块级 `*_KEYS` 元组」时出现，由 `_message_key_tuples` 收。
    """
    found: list[tuple[str | None, re.Pattern[str] | None, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "text":
            continue
        if not isinstance(func.value, ast.Name) or func.value.id != "messages":
            continue
        arg = node.args[0] if node.args else None
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            found.append((arg.value, None, node.lineno))
        elif isinstance(arg, ast.JoinedStr):
            found.append((None, _fstring_key_pattern(arg), node.lineno))
    return found


def _message_key_tuples(tree: ast.Module) -> list[tuple[str, int]]:
    """模块级 `*_KEY` / `*_KEYS` 元组里的字面量键。

    命名约定就是可检查性本身：一族在运行期按变量取的键，只有先落成这样一个
    元组，静态守卫才认得出它们是目录键。
    """
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id.endswith(("_KEY", "_KEYS")) for t in node.targets):
            continue
        if not isinstance(node.value, (ast.Tuple, ast.List)):
            continue
        found.extend(
            (element.value, element.lineno)
            for element in node.value.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str) and "." in element.value
        )
    return found


def test_message_keys_are_all_in_the_catalog():
    # 目录里没有的 key 会被 `text()` 原样返回——屏幕上留一个可见的点分串而不是
    # 崩溃（回退纪律与 `plural_forms` 一致），所以只有静态收齐才能在改动当场报红。
    offenders = []
    for module, (_path, tree) in _render_modules().items():
        for key, pattern, lineno in _accessor_key_arguments(tree):
            if pattern is not None:
                if not any(pattern.match(name) for name in en.MESSAGES):
                    offenders.append(f"{module}:{lineno} message key pattern {pattern.pattern!r}")
            elif key not in en.MESSAGES:
                offenders.append(f"{module}:{lineno} message key {key!r}")
        for key, lineno in _message_key_tuples(tree):
            if key not in en.MESSAGES:
                offenders.append(f"{module}:{lineno} message key {key!r}")
    assert offenders == [], f"message keys missing from messages.en.MESSAGES: {offenders}"


def test_no_orphan_message_keys():
    # 搬迁漏删的反向守卫：目录里每条都得有人引用。引用形式有三种——字面量 key、
    # `messages.text(f"…{name}…")` 的模式匹配、以及 `*_KEYS` 元组里的字面量。前者
    # 按「渲染层的任意字符串常量」收，所以从变量取键的那几处（turn 的成功词、
    # display 的状态词、dispatch 的三条重试文案）也算数。
    referenced: set[str] = set()
    patterns: list[re.Pattern[str]] = []
    for _module, (_path, tree) in _render_modules().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                referenced.add(node.value)
        patterns.extend(pattern for _key, pattern, _lineno in _accessor_key_arguments(tree) if pattern is not None)
    orphans = sorted(key for key in en.MESSAGES if key not in referenced and not any(p.match(key) for p in patterns))
    assert orphans == [], f"orphan catalog keys (nothing references them): {orphans}"


# 迁移后仍留在渲染层的自然语言字面量，逐条带理由。新增一条内联文案会当场
# 报红：要么走 `messages.text()`，要么在这里说明它为什么不是文案。
_ALLOWED_NON_MESSAGE_TEXT = {
    # /help 左列：命令与键位的写法，是标识符不是句子（同 D13 的工具显示名）。
    "/exit, /quit",
    "/attach <path>",
    "Alt+V / Ctrl+V",
    "@planner <task>, /plan <task>",
    "/skill [list | reload | <name> [task]]",
    "/rollback [id|--last-turn], Esc Esc",
    "/resume [id|latest]",
    "/delete-run <id>",
    "/prune-runs --done",
    # 模型侧通道：工具结果的 feedback 与持久化的 cancel reason。翻译它们会让
    # 模型上下文与审计记录随 locale 变（同 D13 对审计记录的顾虑）。
    "invalid question payload",
    "user question canceled",
    "user pressed Esc to stop the current turn",
    # 值预览的 repr 形态：类型标识符 + 字段名，不是句子。
    "<list len={}>",
    "<dict keys={}>",
    # `key=value` 内联元数据的字段名（D10 落地形态）。
    "latest={}  compact_at={}",
    "budget={}  threshold={}",
    "{}  hit={}  miss={}  write={}",
    "{} include_body",
    # 外部脚本 / 协议载荷：AppleScript 片段、合成的 unified diff、结果解析键、
    # 正则。
    "the clipboard as «class PNGf»",
    "POSIX path of (the clipboard as «class furl»)",
    "--- {} (before)\n+++ {} (after)\n@@ -1,1 +1,1 @@\n-{}\n+{}",
    "Final URL",
    "[exit code: ",
    r"^\[exit code: (-?\d+)\]\s*$",
    # 审批模式的键：与 `AgentSession.approval_mode_label()` 的返回值同词汇，
    # 只翻字面量会让同一处的样式查表与显示值对不上。
    "auto edits",
}

#: 样式词汇自己的家：色板与 prompt_toolkit 样式表必须写得出 `bold underline`、
#: `noreverse noinherit` 这类 rich / pt 的属性串，守卫不看它们（同
#: `_WORDFORM_MODULES` 对词形数据的豁免）。
_STYLE_MODULES = (f"{_PREFIX}.theme", f"{_PREFIX}.controls.style")


def _looks_like_prose(text: str) -> bool:
    """判据：含 CJK，或含空格且有 ≥2 个字母词。低于这条线的 1 词短标签
    （`(empty)` / `new file`）本阶段照样迁移，但不被本守卫守住。"""
    if re.search(r"[一-鿿]", text):
        return True
    return " " in text.strip() and len(re.findall(r"[A-Za-z]{2,}", text)) >= 2


def _documentation_strings(tree: ast.Module) -> set[int]:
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


def _raised_strings(tree: ast.Module) -> set[int]:
    """`raise` 里的异常消息：面向开发者的不变量陈述，不进渲染路径。"""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise):
            for child in ast.walk(node):
                if isinstance(child, (ast.Constant, ast.JoinedStr)):
                    found.add(id(child))
    return found


def test_no_prose_literals_in_the_render_layer():
    # 阶段 9C 的验收标准「渲染层不再持有用户可见字面量」的静态形式。判据见
    # `_looks_like_prose`；docstring、`raise` 的消息、计数名词键（9B 的词形数据）
    # 与 >200 字符的外部脚本载荷按类别排除，其余必须落在带理由的白名单里。
    nouns = {form for forms in en.PLURALS.values() for form in forms.values()}
    offenders = []
    for module, (_path, tree) in _render_modules().items():
        if module in _STYLE_MODULES:
            continue
        skip = _documentation_strings(tree) | _raised_strings(tree)
        # f-string 的字面量段不单独算数：整条已按 `_fstring_text` 还原后判过一次，
        # 段落级重复只会把同一处报两遍。
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                skip.update(id(value) for value in node.values)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Constant, ast.JoinedStr)) or id(node) in skip:
                continue
            if isinstance(node, ast.Constant):
                if not isinstance(node.value, str):
                    continue
                text = node.value
            else:
                text = _fstring_text(node)
            if len(text) > 200 or not _looks_like_prose(text) or text in nouns:
                continue
            # 样式 token（`class:toolbar.status strike` 这类带修饰词的）是标识符。
            if text.startswith("class:") or text in _ALLOWED_NON_MESSAGE_TEXT:
                continue
            offenders.append(f"{module}:{node.lineno} -> {text!r}")
    assert offenders == [], f"prose literals outside the catalog (route them through messages.text): {offenders}"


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

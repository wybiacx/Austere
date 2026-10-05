"""TUI 的依赖环、文案引用、真实键位接线与跨轮状态检查。"""

from __future__ import annotations

import ast
import re

import pytest

from austere.tui.keys import KEY_BINDINGS, KEY_NAMES
from austere.tui.messages import en
from austere.tui.stream import get_event_stream_state
from austere.tui.stream.state import _ReadOnlyToolCall
from tests.helpers.tui_source import (
    render_modules,
    tui_imports,
    tui_modules,
)


def test_module_level_import_graph_is_acyclic():
    modules = tui_modules()
    graph = {
        name: {target for target, _names, _lineno in tui_imports(tree, nested=False) if target != name}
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


_MESSAGE_ACCESSORS = ("text", "hint")


def _accessor_key_arguments(tree: ast.Module) -> list[tuple[str | None, re.Pattern[str] | None, int]]:
    """`messages.text(...)` / `messages.hint(...)` 的首实参：`(字面量 key, f-string 模式, 行号)`。

    键有三种写法，守卫认前两种：字面量；f-string（如
    `f"screens.field.{name}"`，编成一条两端锚定的模式）；以及从变量取的键——
    后者只在「一族键存成模块级 `*_KEYS` 元组」时出现，由 `_message_key_tuples` 收。
    """
    found: list[tuple[str | None, re.Pattern[str] | None, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr not in _MESSAGE_ACCESSORS:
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
    for module, (_path, tree) in render_modules().items():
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


_KEY_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


_HINT_KEY_SURFACES = (
    ("controls.select.", "select"),
    ("controls.wizard.", "wizard"),
    ("controls.input.", "input"),
    ("screens.banner.hint.", "input"),
    ("screens.help.key.", "input"),
    ("live.panel.", "input"),
    ("live.exec.", "input"),
    ("approval.", "input"),
)


def _key_surfaces() -> dict[str, set[tuple]]:
    """三个控件各自**实际注册**的按键序列。

    直接从真实的 `KeyBindings` 读，而不是照着源码抄一份期望表——抄一份就又是
    第二处「哪个键做什么」的声明，正是本守卫要防的那件事。
    """
    from types import SimpleNamespace

    from prompt_toolkit.input import DummyInput
    from prompt_toolkit.output import DummyOutput

    from austere.tui.controls.input_keys import build_input_key_bindings
    from austere.tui.controls.select import build_select_app
    from austere.tui.controls.wizard import build_question_wizard_app

    # 构建期只读这两个谓词（包进 Condition，惰性求值），够撑起整张绑定表。
    controller = SimpleNamespace(_chip_focused=lambda: False, _panel_open=lambda: False)
    # 选项给满 9 个，是因为
    # 选单的数字绑定按**当前页行数**封顶（`max_digit_count`）——`1-9` 是满档
    # 写法，要验证机制能绑到 9，探针就得给得出 9 行。
    select = build_select_app(
        "t",
        [(str(index), f"choice {index}") for index in range(9)],
        input=DummyInput(),
        output=DummyOutput(),
    )
    wizard = build_question_wizard_app(
        [{"title": "q", "why": "", "multiple": True, "options": [("a", "A")]}],
        input=DummyInput(),
        output=DummyOutput(),
    )
    return {
        "input": {binding.keys for binding in build_input_key_bindings(controller).bindings},
        "select": {binding.keys for binding in select.key_bindings.bindings},
        "wizard": {binding.keys for binding in wizard.key_bindings.bindings},
    }


def _normalized_key_sequence(sequence: tuple[str, ...]) -> tuple:
    """按 prompt_toolkit 自己的规则归一（`"c-j"` → `Keys.ControlJ`）。

    借它的 `KeyBindings.add` 来做，而不是自己映射一遍 `Keys` 枚举：归一规则是
    库的，复制一份就会在库升级时悄悄对不上。
    """
    from prompt_toolkit.key_binding import KeyBindings

    probe = KeyBindings()
    probe.add(*sequence)(lambda event: None)
    return probe.bindings[0].keys


def test_key_placeholders_are_bound_on_the_surface_that_shows_them():
    # 不变量 13 的可检查部分：提示里写到的键，在显示这条提示的控件上必须真的
    # 绑过。曾漏掉的四项（Ctrl+V、↓ 聚焦 chip、面板 x、Esc Esc）是反过来的
    # 方向——绑了没说；这一条守的是「说了没绑」，两者合起来才是同步。
    surfaces = _key_surfaces()
    offenders = []
    for message_key, template in sorted(en.MESSAGES.items()):
        names = [name for name in _KEY_PLACEHOLDER.findall(template) if name in KEY_NAMES]
        if not names:
            continue
        surface = next(
            (
                name
                for prefix, name in sorted(_HINT_KEY_SURFACES, key=lambda row: -len(row[0]))
                if message_key.startswith(prefix)
            ),
            None,
        )
        if surface is None:
            offenders.append(f"{message_key} mentions {names} but no surface owns it")
            continue
        for name in names:
            for sequence in KEY_BINDINGS[name]:
                if _normalized_key_sequence(sequence) not in surfaces[surface]:
                    offenders.append(f"{message_key} advertises {name!r} but {surface} never binds {sequence}")
    assert offenders == [], f"hints out of sync with the real key bindings: {offenders}"


def test_help_key_rows_are_bound_on_the_input_app():
    # `/help` 键位节的左列不经目录（键位写法是标识符），所以上一条守卫看不到
    # 它——那一列正是 D23 声称的「全表」，没人守就会漂成一张过期的清单。
    from austere.tui.screens.banner import _KEY_ROWS

    registered = _key_surfaces()["input"]
    offenders = [
        f"/help row {name!r} advertises {key_name!r} but the input app never binds {sequence}"
        for names, name in _KEY_ROWS
        for key_name in names
        for sequence in KEY_BINDINGS[key_name]
        if _normalized_key_sequence(sequence) not in registered
    ]
    assert offenders == [], f"/help key rows out of sync with the real key bindings: {offenders}"


_SHARED_NAVIGATION_KEYS = ("vim", "digits")


def test_shared_navigation_keys_are_discoverable_in_help():
    # 「三个列表控件共享一套导航约定」这件事，三个控件自己的图例都在跟宽度
    # 抢列、只列最短路径，所以 `/help` 的键位节是 hjkl 与 1-9 唯一的可发现处
    # ——漏了它们，等于交付了一个用户查不到的约定。
    from austere.tui.screens.banner import _KEY_ROWS

    advertised = {key_name for names, _name in _KEY_ROWS for key_name in names}
    assert set(_SHARED_NAVIGATION_KEYS) <= advertised


def test_shared_navigation_keys_are_bound_on_every_list_control():
    # 上一条只保证 `/help` 说了，这一条保证三个控件都做到。分开写是因为它们的
    # 失败含义不同：一条是「用户查不到」，另一条是「查到了但按下去没反应」。
    surfaces = _key_surfaces()
    offenders = [
        f"{surface} never binds {sequence} (advertised as {key_name!r} in /help)"
        for key_name in _SHARED_NAVIGATION_KEYS
        for sequence in KEY_BINDINGS[key_name]
        for surface in ("select", "wizard", "input")
        if _normalized_key_sequence(sequence) not in surfaces[surface]
    ]
    assert offenders == [], f"shared navigation keys missing from a list control: {offenders}"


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

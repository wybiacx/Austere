"""Token 单点与单一实现的守卫 — `austere/tui/` 的颜色、字形、块装配与文件粒度
（doc/tui_unification.md 阶段 12A；契约现状见 doc/tui_contract.md）。

与同目录的 `test_tui_structure.py` 分文件，是因为两者被读取的理由不同：那边守的是
**模块之间**的关系（依赖方向、状态归属、文案与键位的同源），这边守的是**一个概念
只有一个定义点**（颜色只在 `theme.py`、字形只在 `GLYPHS`、块只由
`blocks/result.py` 装配、时长只由 `layout/counting.py` 格式化）。共用的 AST 取数
在 `tests/helpers/tui_source.py`。

每条守卫都配一张**逐条带理由的豁免表**而不是一个布尔开关：豁免本身就是文档——
下一个人看到 `markdown/wrap.py` 在字形豁免里，会读到「那是 CJK 断行标点集」，而
不是以为守卫坏了。
"""

from __future__ import annotations

import ast
import re

from austere.tui.theme import GLYPHS
from tests.helpers.tui_source import (
    PREFIX as _PREFIX,
)
from tests.helpers.tui_source import (
    documentation_strings,
    fstring_text,
    raised_strings,
    render_modules,
    tui_imports,
    tui_modules,
)

# ── 不变量 1：单一 token 源（阶段 12A，台账阶段 4 遗留风险） ─────────────────

#: 颜色的两种写法。`ansi*` 那条必须带词边界——`transient` 里就藏着一个 `ansi`
#: （`display.py` / `approval.py` 各一处），不带边界会当场假阳性。
_COLOR_LITERALS = (
    re.compile(r"#[0-9a-fA-F]{6}\b"),
    re.compile(r"#[0-9a-fA-F]{3}\b"),
    re.compile(r"\bansi(?:white|black|red|green|yellow|blue|magenta|cyan|gray|grey|bright\w*|default)\b"),
)

#: 颜色字面量唯一的家。`controls/style.py`、`live/animation.py`、
#: `tools/renderers/execution.py` 读 `PALETTE[...]` 取值，不写字面量——读取不受
#: 本守卫影响，它只看字符串常量。
_PALETTE_MODULE = f"{_PREFIX}.theme"


def test_no_color_literals_outside_the_token_layer():
    # 不变量 1 的颜色部分。阶段 4 建了 token 层却只留 grep 人工复核（台账在那条
    # 遗留风险里点名要这条 meta-test）：色板声称自己是「所有颜色集中点」正是
    # C3/C5 当初失守的地方——diff 底色与 shimmer 端点都曾是别处的裸字面量，而
    # 它们不会让任何测试变红，只会让「换主题」这件事悄悄地做不到。
    offenders = []
    for module, (_path, tree) in tui_modules().items():
        if module == _PALETTE_MODULE:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            for pattern in _COLOR_LITERALS:
                match = pattern.search(node.value)
                if match:
                    offenders.append(f"{module}:{node.lineno} -> {match.group(0)!r} (define it in theme.PALETTE)")
    assert offenders == [], f"color literals outside the token layer: {offenders}"


# ── 不变量 8：一符一义（阶段 12A） ──────────────────────────────────────────

#: GLYPHS 里值相同的键组，逐组带理由。集合相等而不是子集：多一组重复值是「一符
#: 二义」当场发生，少一组则说明某个字形改了值而这里没跟上。
_INTENTIONAL_GLYPH_SYNONYMS = {
    # 同一条细横线：section rule 与 context gauge 的空槽都是「一段留白的横向
    # 结构」，不是两个语义共用一个符号。
    ("gauge_empty", "section_rule"),
    # 同一个指向记号：输入框提示符与菜单游标都表示「这里是当前焦点」。
    ("menu_cursor", "prompt_prefix"),
}

#: `markdown/wrap.py` 的 `_CLOSING_PUNCTUATION` 是 CJK 断行分类集，里面的 `…`
#: 是**标点**（不能出现在行首的那一类），不是省略号标记。它是唯一一处需要按
#: 字符枚举而不能按 token 取值的地方。
_GLYPH_LITERAL_EXEMPT_MODULES = (f"{_PREFIX}.markdown.wrap",)


def test_glyph_table_has_no_unrecorded_duplicate_values():
    # 「一符一义」里的**义**不在代码里，静态判不出。可以判的是它的必要条件：
    # 两个 token 取到同一个字符时，必须有人说过为什么。T7（`●` 一符二义）就是
    # 这条不成立的样子。
    by_value: dict[str, list[str]] = {}
    for name, value in GLYPHS.items():
        by_value.setdefault(value, []).append(name)
    synonyms = {tuple(sorted(names)) for names in by_value.values() if len(names) > 1}
    assert synonyms == _INTENTIONAL_GLYPH_SYNONYMS, (
        f"glyph synonym set changed: {sorted(synonyms)} != {sorted(_INTENTIONAL_GLYPH_SYNONYMS)}"
    )


def test_no_bare_glyph_literals_outside_the_token_layer():
    # 不变量 1 的字形部分 + 不变量 8 的可检查半边：字形只能按 token 取。手打一个
    # `⎿` 不会有任何测试变红，但它绕过了 token 层，也就绕过了「这个符号已经有
    # 主人了吗」这个问题——一符二义正是这样长出来的。
    glyph_chars = {char for value in GLYPHS.values() for char in value if not char.isascii()}
    offenders = []
    for module, (_path, tree) in tui_modules().items():
        if module == _PALETTE_MODULE or module in _GLYPH_LITERAL_EXEMPT_MODULES:
            continue
        # docstring 里画渲染样例（`│  body row 1`）是文档，不是渲染路径。
        skip = documentation_strings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or id(node) in skip:
                continue
            used = sorted(glyph_chars & set(node.value))
            if used:
                offenders.append(f"{module}:{node.lineno} -> {''.join(used)!r} (take it from theme.GLYPHS)")
    assert offenders == [], f"bare glyph literals outside the token layer: {offenders}"


# ── 不变量 3：一个视觉概念一个实现（阶段 12A，台账阶段 8A 遗留风险） ────────

#: 块语法原语的属主：`layout/rules.py` 定义它们，`blocks/result.py` 是唯一的
#: 装配点（`block` / `branch_row` / `labeled_block`）。
_BLOCK_GRAMMAR_NAMES = frozenset({"left_ruled", "branch_ruled", "LeftRuled", "BranchRuled"})
_BLOCK_GRAMMAR_OWNERS = (f"{_PREFIX}.layout", f"{_PREFIX}.layout.rules", f"{_PREFIX}.blocks.result")

#: 唯一一处直接用竖条原语而不经块构造器的地方：横幅整体套在栏内，**没有头行**
#: ——它不是「头行 + 体」这个语法的实例，套 `block()` 反而要造一个假头。
_BLOCK_GRAMMAR_EXEMPT_MODULES = (f"{_PREFIX}.screens.banner",)


def test_block_grammar_is_built_only_by_the_block_constructors():
    # 阶段 8A 把 24 处手写装配折成了一个构造点，但只留 grep 兜底，它自己的遗留
    # 风险写着「阶段 12 的 meta-test 是它的归宿」。没有它，新增一处
    # `Group(head, Text(""), left_ruled(…))` 不会红——8A 之前正是这样长出四种
    # 写法的。
    #
    # 两条路都堵：`from … import left_ruled` 看导入名，`layout.left_ruled(…)`
    # 看属性名。只查导入名是不够的——`from austere.tui import layout` 与
    # `import austere.tui.layout` 都不带出任何名字（模块级 `import` 语句本来就
    # 没有名字可查），那两种写法会整个绕过去。属性名这一条与导入形式无关，所以
    # 它才是真正兜底的那条。
    offenders = []
    for module, (_path, tree) in tui_modules().items():
        if module in _BLOCK_GRAMMAR_OWNERS or module in _BLOCK_GRAMMAR_EXEMPT_MODULES:
            continue
        for target, names, lineno in tui_imports(tree, nested=False):
            leaked = sorted(_BLOCK_GRAMMAR_NAMES.intersection(names))
            if leaked:
                offenders.append(f"{module}:{lineno} imports {target}.{'/'.join(leaked)}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _BLOCK_GRAMMAR_NAMES:
                offenders.append(f"{module}:{node.lineno} reaches .{node.attr} through a module object")
    assert offenders == [], f"block grammar assembled outside blocks/result.py (use block()/branch_row()): {offenders}"


#: 时长格式化的单一策略（D16）住在 `layout/counting.py`；`layout` 门面再导出。
_DURATION_OWNERS = (f"{_PREFIX}.layout", f"{_PREFIX}.layout.counting")

#: `timeout={n}s` 渲染的是**超时参数**不是已耗时长——`format_duration` 会把
#: `120` 变成 `2m 0s`，那是另一个概念的格式。具名豁免而不是路由过去。
_DURATION_EXEMPT_MODULES = (f"{_PREFIX}.tools.renderers.execution",)

#: 「一个数字紧跟时间单位」的 f-string 形状。目录条目（`restarting in {delay}s`）
#: 不在渲染层，`render_modules()` 已经把 messages 包摘出去了。
_INLINE_DURATION = re.compile(r"\{\}\s*(?:ms|s)\b")


def test_duration_is_formatted_only_by_the_counting_module():
    # T3 是「同一次 bash 调用在 transcript 与 spinner 里格式不同」——四份实现，
    # 谁都不知道自己不是唯一一份。3B 折成一个格式化器后没有守卫，第二份随时
    # 可以再长出来。
    offenders = []
    for module, (_path, tree) in render_modules().items():
        if module in _DURATION_OWNERS or module in _DURATION_EXEMPT_MODULES:
            continue
        skip = documentation_strings(tree) | raised_strings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.JoinedStr) or id(node) in skip:
                continue
            match = _INLINE_DURATION.search(fstring_text(node))
            if match:
                offenders.append(f"{module}:{node.lineno} -> {match.group(0)!r} (use layout.format_duration)")
    assert offenders == [], f"duration formatted outside layout/counting.py: {offenders}"


#: `console` 与 `display` 是**跨层单例服务**，不是某一层的普通成员（台账阶段 9
#: 与 9D 各登记过一次「层级表与实际依赖不符」，建议按服务层修订）。真实的边界
#: 是另一条：下面这些包是**纯 renderable 生产者**——给它们输入，它们返回可渲染
#: 对象，不自己往终端上打，也不问「现在有没有 live region」。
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


# ── 不变量 14：一个文件一个被读取的理由（阶段 12A） ──────────────────────────

#: 审查阈值（重构约束）。它是「读取成本」的下游指标：改一处样式却要载入两千行
#: 无关实现，既挤占上下文预算，也把无关代码当噪声引进判断。
_REVIEW_LINE_THRESHOLD = 800

#: 具名豁免，只许缩不许长。`adapter.py` 是协议门面：`RunEventSink` /
#: `PromptIO` / `ApprovalUI` 三套协议实现加 turn 生命周期编排，渲染职责已在
#: 阶段 9D 下沉到 `live/` 与 `controls/`，审批分支下沉到 `approval.py`。下一次
#: 它再长就只能拆类了（阶段 9D 的原话）——所以上限钉在当前实际行数，任何增长
#: 都必须先把它降下来。
_LINE_BUDGET_EXEMPTIONS = {f"{_PREFIX}.adapter": 1014}


def test_no_tui_module_exceeds_the_review_threshold():
    # 阈值此前只靠每个阶段在台账里手抄行数，没有任何测试数过。棘轮的意义在
    # 反方向：已经拆开的文件不许重新长回去。
    offenders = []
    for module, (path, _tree) in tui_modules().items():
        lines = len(path.read_text(encoding="utf-8").splitlines())
        budget = _LINE_BUDGET_EXEMPTIONS.get(module, _REVIEW_LINE_THRESHOLD)
        if lines > budget:
            offenders.append(f"{module}: {lines} > {budget}")
    assert offenders == [], (
        "modules over their line budget — split them by concern, or (for an exemption) "
        f"lower its recorded cap after shrinking: {offenders}"
    )


def test_the_line_budget_exemptions_are_still_needed():
    # 豁免表本身也要棘轮：一个文件缩到阈值以下之后，它的豁免条目就是一张过期的
    # 许可证，留着只会让下一次增长悄悄用掉它。
    stale = []
    modules = tui_modules()
    for module, budget in _LINE_BUDGET_EXEMPTIONS.items():
        assert module in modules, f"line-budget exemption for a module that no longer exists: {module}"
        lines = len(modules[module][0].read_text(encoding="utf-8").splitlines())
        if lines <= _REVIEW_LINE_THRESHOLD:
            stale.append(f"{module}: {lines} <= {_REVIEW_LINE_THRESHOLD}")
        elif lines < budget:
            stale.append(f"{module}: {lines} < recorded cap {budget} (lower the cap)")
    assert stale == [], f"stale line-budget exemptions: {stale}"

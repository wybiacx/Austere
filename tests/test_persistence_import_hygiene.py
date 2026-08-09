"""persistence 包导入卫生守卫。

instructions.sources → resources → resources.plan → persistence.plan_file →
store 构成一条绕回 persistence 包的回边。persistence 模块若在模块级
（急切）导入 austere.core.instructions / austere.core.resources，包的可导入性
就会依赖两个包外事实：instructions/__init__ 在导入 sources 之前已绑定
InstructionBundle，以及上游入口恰好先加载 instructions。本测试把
"persistence 包模块级不触碰这两个包"钉成不变式（TYPE_CHECKING 块与
函数内延迟导入不受限，见 snapshot.py / codec.py 的注释）。

不用子进程导入测试的原因：`import austere.core.persistence` 必先执行父包
austere/__init__，而它经 api→app.runtime 把 instructions 先加载完，测不到
persistence-first 的导入顺序。
"""

import ast
from pathlib import Path

PERSISTENCE_ROOT = Path(__file__).resolve().parents[1] / "austere" / "core" / "persistence"
FORBIDDEN_MODULE_PREFIXES = ("austere.core.instructions", "austere.core.resources")


def _eager_module_imports(tree: ast.Module) -> list[str]:
    """模块级急切导入的模块名（不含 if TYPE_CHECKING / 函数体内的延迟导入）。"""
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


def test_persistence_modules_do_not_eagerly_import_instructions_or_resources():
    offenders: list[str] = []
    for path in sorted(PERSISTENCE_ROOT.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _eager_module_imports(tree):
            if module.startswith(FORBIDDEN_MODULE_PREFIXES):
                offenders.append(f"{path.name}: {module}")
    assert not offenders, (
        f"persistence 模块出现对 instructions/resources 的模块级急切导入，会重新引入对包外导入顺序的依赖：{offenders}"
    )

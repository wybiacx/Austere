"""快照场景注册表 — Scenario 数据类与全局注册器。

场景是「一个可复现的渲染动作」：在钉扎环境 + 全新快照 console 下执行 `run`，
harness 按 `kind` 捕获产物。`covers` 是覆盖守恒标签（meta-test 断言必需集合
被标签并集包含），命名约定：``kind:<EventKind 名>`` / ``renderer:<工具名>`` /
``sheet:<原语表名>``。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

#: 三种捕获面。console：经 TUI console 单例渲染，导出 .txt（纯文本）+ .ansi
#: （truecolor ANSI，同一次渲染）。fragments：run 返回 prompt_toolkit fragment
#: 列表（或行列表），序列化为 .fragments（带样式）+ .txt（纯文本）。grid：run
#: 返回字符栅格行（写屏光栅化），导出 .txt。
SCENARIO_KINDS = ("console", "fragments", "grid")


@dataclass(frozen=True)
class Scenario:
    name: str
    family: str
    run: Callable[[], object]
    kind: str = "console"
    width: int = 100
    height: int = 40
    covers: tuple[str, ...] = ()

    def key(self) -> str:
        return f"{self.family}/{self.name}"


SCENARIOS: list[Scenario] = []


def register(entry: Scenario) -> Scenario:
    if entry.kind not in SCENARIO_KINDS:
        raise ValueError(f"unknown scenario kind: {entry.kind!r}")
    SCENARIOS.append(entry)
    return entry


def scenario(
    name: str,
    family: str,
    *,
    kind: str = "console",
    width: int = 100,
    height: int = 40,
    covers: tuple[str, ...] = (),
):
    """装饰器形式的注册入口，场景模块的主要写法。"""

    def decorate(fn: Callable[[], object]) -> Callable[[], object]:
        register(Scenario(name=name, family=family, run=fn, kind=kind, width=width, height=height, covers=covers))
        return fn

    return decorate


def all_scenarios() -> list[Scenario]:
    """全部已注册场景；导入场景包触发注册（幂等）。"""
    from tests.helpers.tui_snapshot import scenarios  # noqa: F401  导入即注册

    return list(SCENARIOS)

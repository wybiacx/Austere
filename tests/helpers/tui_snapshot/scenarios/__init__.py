"""场景包 — 导入即注册全部场景族。

族与 `doc/tui_unification.md` 阶段 1 计划一致：transcript / tools / approval /
screens / replay / live / markdown / sheets。
"""

from __future__ import annotations

from tests.helpers.tui_snapshot.scenarios import (  # noqa: F401  导入即注册
    approval,
    live,
    markdown,
    replay,
    screens,
    sheets,
    tools,
    transcript,
)

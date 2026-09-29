"""场景包 — 导入即注册全部场景族。

八个族：transcript / tools / approval / screens / replay / live / markdown /
sheets。覆盖面守恒由 `tests/tui/test_snapshot_facility.py` 守住。
"""

from __future__ import annotations

from tests.helpers.tui_snapshot.scenarios import (  # noqa: F401  导入即注册
    approval,
    fullscreen,
    live,
    markdown,
    replay,
    screens,
    sheets,
    tools,
    transcript,
)

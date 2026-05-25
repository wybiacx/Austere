"""v2 REPL 共享可变状态（mode/provider/model/approval auto）。

不依赖 prompt_toolkit / Rich，纯数据。供 prompt.py 的 bottom toolbar 和
events.py / approval.py 的 auto-approve 判断共用。
"""

from __future__ import annotations


UI_STATUS_V2: dict[str, object] = {
    "mode": "react-v2",
    "provider": "",
    "model": "",
    "mcp": False,
    "approval_auto": False,
}


def set_ui_status_v2(**kwargs: object) -> None:
    UI_STATUS_V2.update(kwargs)


def toggle_approval_auto_v2() -> bool:
    UI_STATUS_V2["approval_auto"] = not UI_STATUS_V2["approval_auto"]
    return bool(UI_STATUS_V2["approval_auto"])


def is_approval_auto_v2() -> bool:
    return bool(UI_STATUS_V2["approval_auto"])

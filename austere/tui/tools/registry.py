"""renderer 注册表：register / get_renderer 与未注册工具的兜底实例。

独立成文件是为了不成环：`renderers/subagent.py` 需要 `get_renderer`，而
`tools/__init__.py` 需要 import 全部 renderer 模块来触发注册。
"""

from __future__ import annotations

from austere.tui.tools.base import ToolRenderer, declare_display_path_keys

_REGISTRY: dict[str, ToolRenderer] = {}
_GENERIC = ToolRenderer()


def register(renderer: ToolRenderer) -> ToolRenderer:
    _REGISTRY[renderer.name] = renderer
    declare_display_path_keys(renderer.name, renderer.display_path_keys)
    return renderer


def get_renderer(name: str) -> ToolRenderer:
    return _REGISTRY.get(name, _GENERIC)

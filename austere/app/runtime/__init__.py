"""app 层 runtime 包：AgentRuntimeV2 facade 与其职责子模块。

薄 re-export 层，只做名字聚合，不放逻辑（issues/007：包 __init__ 过重会制造
循环导入）。外部一律 `from austere.app.runtime import ...`，子模块路径是
包内实现细节。
"""

from austere.app.runtime.compaction import ManualCompactTier
from austere.app.runtime.core import AgentRuntimeV2
from austere.app.runtime.shared import (
    MANUAL_COMPACT_GRAPH,
    REMOVED_PLAN_NODES,
    RESUME_GRAPH_KEY,
)

# LLMFactory 的 re-export 是 load-bearing：测试以
# "austere.app.runtime.LLMFactory.create_llm" 做类属性 patch，
# 只要这里可解析到同一个类对象，patch 就对装配路径生效。
from austere.core.llm import LLMFactory

__all__ = [
    "MANUAL_COMPACT_GRAPH",
    "REMOVED_PLAN_NODES",
    "RESUME_GRAPH_KEY",
    "AgentRuntimeV2",
    "LLMFactory",
    "ManualCompactTier",
]

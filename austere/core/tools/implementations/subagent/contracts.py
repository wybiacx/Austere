"""core↔app 边界契约:派生只读探索子 agent 的请求/结果/执行器协议。

工具实现(core)只依赖这里的类型;真正构建并运行子 runtime 的执行器由 app 层
注入(core 不得 import app/api,见 AGENTS.md 包边界)。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

from austere.core.runtime.event import Event
from austere.core.runtime.step import Usage

SUBAGENT_TOOL_NAME = "explore"


@dataclass(frozen=True)
class SubagentRequest:
    task: str
    expected_output: str


SubagentRunStatus = Literal["completed", "partial", "timeout", "error"]


@dataclass(frozen=True)
class SubagentOutcome:
    """一次派生的结局。业务失败以 status 编码,不用异常传递。

    status 语义:completed=正常回流;partial=中途失败但有战果(含 max_steps);
    timeout=墙钟超时(同样带部分战果);error=零战果的彻底失败(如配置/key 缺失)。
    """

    status: SubagentRunStatus
    answer: str
    run_id: str = ""
    model: str = ""
    steps: int = 0  # 图节点粒度(gate/llm/tools 各计一步)
    tool_call_count: int = 0
    duration_ms: int = 0
    usage: Usage = field(default_factory=Usage)
    failure_reason: str = ""
    # 子 run 的工具调用足迹("name(compact-args)" 行,由执行器生成并封顶),
    # 部分回流时给主 agent 一份"探过哪里"的线索。
    explored: tuple[str, ...] = ()


class SubagentExecutor(Protocol):
    """app 层注入的派生执行器。

    实现是一个普通可等待操作:必须及时响应取消(CancelledError 传播进子
    run,子 runtime 在 finally 中关闭);对 CancelledError/KeyboardInterrupt
    只放行不吞;其余结局一律以 SubagentOutcome 返回。on_event 收到的是子
    run 的原始事件流。

    await 拓扑由调用方决定:同步路径(run_in_background=false)在工具调用
    的 await 链上直接 await,父 run 的取消原样传播进子 run;后台路径由
    SubagentTaskRegistry 在全新 contextvars.Context 中以 asyncio.Task 运行
    (绝不继承 spawn 调用的 ToolExecutionContext,否则子 run 的流式发射会
    误写已失效的父 stream_sink),取消由 subagent_kill / runtime.close()
    驱动,而非父 run 的 await 链。
    """

    async def __call__(
        self,
        request: SubagentRequest,
        *,
        on_event: Callable[[Event], None] | None = None,
    ) -> SubagentOutcome: ...

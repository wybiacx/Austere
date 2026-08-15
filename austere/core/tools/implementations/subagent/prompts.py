"""子 agent 的逐次任务消息:执行 spec 的固化模板。

设计依据 doc/subagent_design.md §6:产出契约(expected_output)由主 agent
逐次填写。身份/只读边界/方法与汇报规则不在这里——它们已升入子 runtime 的
常驻 explorer profile(austere/core/prompts/catalog.py 的 EXPLORER_* 层),
本模板只渲染每次派生都不同的部分,避免同一表面出现两份声部。
"""

from __future__ import annotations

from austere.core.tools.implementations.subagent.contracts import SubagentRequest


def render_subagent_prompt(request: SubagentRequest) -> str:
    return (
        f"## TASK\n{request.task}\n\n"
        f"## OUTPUT CONTRACT (your final answer must follow this exactly)\n"
        f"{request.expected_output}"
    )

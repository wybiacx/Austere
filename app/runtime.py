"""Agent and tool lifecycle management for the REPL."""

from dataclasses import dataclass, field

from core.agent.austere_plan_solve import AusterePlanSolve
from core.agent.austere_react import AustereReAct
from core.agent.austere_reflection import AustereReflection
from core.mcp.client import MCPToolManager
from core.mcp.config import build_manager, create_default_configs
from core.tools import create_default_registry
from core.tools.base import ToolRegistry

from app.config import ROLE_PROMPT


def build_react(llm_config: dict, tools: ToolRegistry | MCPToolManager, max_iters: int) -> AustereReAct:
    return AustereReAct(
        name="austere-react",
        role_prompt=ROLE_PROMPT,
        tools=tools,
        llm_config=llm_config,
        max_iterations=max_iters,
    )


def build_plan(llm_config: dict, tools: ToolRegistry | MCPToolManager) -> AusterePlanSolve:
    return AusterePlanSolve(
        name="austere-plan-solve",
        tools=tools,
        llm_config=llm_config,
    )


def build_reflection(llm_config: dict, tools: ToolRegistry | MCPToolManager) -> AustereReflection:
    return AustereReflection(
        name="austere-reflection",
        tools=tools,
        llm_config=llm_config,
    )


@dataclass
class AgentRuntime:
    llm_config: dict
    use_mcp: bool
    mcp_mode: str = "sandbox"
    mcp_workspace: list[str] | None = None
    max_iters: int = 10
    agents: dict[str, object] = field(default_factory=dict)
    mcp_manager: MCPToolManager | None = None
    tool_registry: ToolRegistry | None = None

    async def start(self) -> None:
        if self.use_mcp:
            configs = create_default_configs(mode=self.mcp_mode, workspace=self.mcp_workspace)
            self.mcp_manager = await build_manager(configs)
        else:
            self.tool_registry = create_default_registry()

    async def close(self) -> None:
        if self.mcp_manager:
            await self.mcp_manager.close()

    def tools(self) -> ToolRegistry | MCPToolManager:
        if self.mcp_manager:
            return self.mcp_manager
        if self.tool_registry:
            return self.tool_registry
        raise RuntimeError("AgentRuntime.start() must be called before tools are requested")

    def get_agent(self, mode: str):
        if mode not in self.agents:
            tools = self.tools()
            if mode == "react":
                self.agents[mode] = build_react(self.llm_config, tools, self.max_iters)
            elif mode == "plan":
                self.agents[mode] = build_plan(self.llm_config, tools)
            elif mode == "reflect":
                self.agents[mode] = build_reflection(self.llm_config, tools)
            else:
                raise ValueError(f"Unknown mode: {mode}")
        return self.agents[mode]


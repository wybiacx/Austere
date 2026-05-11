from typing import TypedDict, Annotated

from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    iteration: int


def agent_node(state: AgentState) -> dict:
    iteration = state["iteration"]

    if iteration == 0:
        return {
            "messages": [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "call_1", "name": "calculator", "args": {"expression": "2+3"}}
                    ],
                }
            ],
            "iteration": iteration + 1,
        }

    if iteration == 1:
        return {
            "messages": [{"role": "assistant", "content": "答案是5"}],
            "iteration": iteration + 1,
        }

    return {
        "messages": [{"role": "assistant", "content": "我结束了"}],
        "iteration": iteration + 1,
    }


def tools_node(state: AgentState) -> dict:
    last_msg = state["messages"][-1]

    # add_messages 会将 dict 转成 LangChain Message 对象，所以用 attribute 访问
    tc = last_msg.tool_calls[0]

    if tc["name"] == "calculator":
        result = str(eval(tc["args"]["expression"]))
    else:
        result = "unknown tool"

    return {
        "messages": [
            {"role": "tool", "tool_call_id": tc["id"], "content": result}
        ]
    }


def route_after_agent(state: AgentState) -> str:
    last_msg = state["messages"][-1]
    if hasattr(last_msg, "tool_calls") and last_msg.tool_calls:
        return "tools"
    return END


def build_react_graph():
    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.set_entry_point("agent")
    graph.add_edge("tools", "agent")
    graph.add_conditional_edges("agent", route_after_agent)
    return graph.compile()


app = build_react_graph()

result = app.invoke({
    "messages": [{"role": "user", "content": "2+3 等于多少？"}],
    "iteration": 0,
})

for m in result["messages"]:
    print(m)

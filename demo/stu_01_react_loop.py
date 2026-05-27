from typing import Annotated, TypedDict

from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages

# State 定义


class AgentState(TypedDict):
    messages: Annotated[list, add_messages]
    iteration: int


def agent_node(state: AgentState) -> dict:

    iteration = state["iteration"]

    new_msg = []

    if iteration == 0:
        new_msg.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call_1", "name": "calculator", "args": {"expression": "2+3"}}],
            }
        )
    elif iteration == 1:
        new_msg.append(
            {
                "role": "assistant",
                "content": "答案是5",
            }
        )
    else:
        new_msg.append(
            {
                "role": "assistant",
                "content": "我结束了",
            }
        )
    return {"messages": new_msg, "iteration": iteration + 1}


def tools_node(state: AgentState) -> dict:
    latest_msg = state["messages"][-1]

    tc = latest_msg.tool_calls[0]
    if tc["name"] == "calculator":
        result = str(eval(tc["args"]["expression"]))
    else:
        result = "unknown tool"

    msg = {
        "role": "tool",
        "tool_call_id": tc["id"],
        "content": result,
    }
    return {"messages": [msg]}


def route_after_agent(state: AgentState) -> str:

    latest_msg = state["messages"][-1]
    if hasattr(latest_msg, "tool_calls") and latest_msg.tool_calls:
        return "tools"
    else:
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

user_msg = {"role": "user", "content": "2+3 等于多少？"}

result = app.invoke({"messages": user_msg, "iteration": 0})

for m in result["messages"]:
    print(m)

import os
from datetime import UTC, datetime
from typing import Annotated, TypedDict

from dotenv import load_dotenv
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode

load_dotenv()


# --- 工具定义 ---


@tool
def calculator(expression: str) -> str:
    """计算数学表达式，expression 为数学表达式字符串，例如 '2+3*4'。"""
    try:
        result = eval(expression, {"__builtins__": {}}, {})
        return str(result)
    except Exception as e:
        return f"计算错误: {e}"


@tool
def get_current_time() -> str:
    """获取当前 UTC 时间，返回 ISO 8601 格式字符串。"""
    return datetime.now(UTC).isoformat()


# --- State ---


class MessagesState(TypedDict):
    messages: Annotated[list, add_messages]


# --- 图组件 ---


def route_after_agent(state: MessagesState) -> str:
    last_msg = state["messages"][-1]
    if hasattr(last_msg, "tool_calls") and last_msg.tool_calls:
        return "tools"
    return END


def build_graph(model, tools):
    model_with_tools = model.bind_tools(tools)

    def call_model(state: MessagesState) -> dict:
        response = model_with_tools.invoke(state["messages"])
        return {"messages": [response]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", ToolNode(tools))
    graph.set_entry_point("agent")
    graph.add_edge("tools", "agent")
    graph.add_conditional_edges("agent", route_after_agent)
    return graph.compile()


# --- 运行 ---

model = ChatOpenAI(
    model="openai/gpt-5.4-mini",
    api_key=os.getenv("OPENROUTER_API_KEY"),
    base_url="https://openrouter.ai/api/v1",
    extra_body={"reasoning": {"enabled": True}},
)

tools = [calculator, get_current_time]
app = build_graph(model, tools)

result = app.invoke(
    {
        "messages": [{"role": "user", "content": "计算 123 * 456 然后告诉我现在几点"}],
    }
)


def print_result(result: dict) -> None:
    """Pretty-print LangGraph invoke 结果中的 messages。"""
    for m in result["messages"]:
        role = type(m).__name__

        if role == "HumanMessage":
            print(f"\n{'─' * 60}")
            print("[👤 USER]")
            print(f"  {m.content}")
            print(f"{'─' * 60}")

        elif role == "AIMessage":
            # OpenAI 格式：content 是纯字符串，tool_calls 在单独的属性里
            if m.content:
                print("\n[🤖 RESPONSE]")
                print(f"  {m.content}")
            if hasattr(m, "tool_calls") and m.tool_calls:
                for tc in m.tool_calls:
                    print(f"\n[🔧 TOOL CALL] {tc['name']}({tc['args']})")

        elif role == "ToolMessage":
            print(f"  └─ 📋 {m.name} → {m.content.strip()}")

    print(f"\n{'─' * 60}")
    print("[✅ DONE]")


print_result(result)

# --- 字段结构观察 ---
print("\n\n========== RAW FIELDS DUMP ==========")
for i, m in enumerate(result["messages"]):
    role = type(m).__name__
    print(f"\n--- [{i}] {role} ---")
    print(f"  type: {type(m).__module__}.{role}")
    for k, v in m.__dict__.items():
        val_repr = repr(v)
        if len(val_repr) > 300:
            val_repr = val_repr[:300] + "..."
        print(f"  .{k}: {val_repr}")

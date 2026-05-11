
from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langchain_core.tools import tool
from typing import Annotated, TypedDict
import math
import operator
import os
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()

_SAFE_LOCALS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "range": range,
    "sorted": sorted,
    "list": list,
    "dict": dict,
    "tuple": tuple,
    "set": set,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "any": any,
    "all": all,
    "math": math,
}

_SAFE_GLOBALS = {
    "__builtins__": {},
    **{k: getattr(operator, k) for k in dir(operator) if not k.startswith("_")},
}

@tool
def calculator(expression: str) -> str:
    """Safely evaluate a mathematical expression and return the result."""
    try:
        result = eval(expression, _SAFE_GLOBALS, _SAFE_LOCALS)
        return str(result)
    except Exception as e:
        return f"Error evaluating expression: {e}"
    
@tool
def get_current_time(format: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    """Return the current date and time."""
    now = datetime.now(tz=timezone.utc)
    return now.strftime(format)


class MessagesState(TypedDict):
    messages: Annotated[list, add_messages]
    

def make_agent_node(model_with_tools):

    def agent_node(state: MessagesState,) -> dict:
        response = model_with_tools.invoke(state["messages"])
        return {"messages": [response]}
    
    return agent_node

def route_after_agent(state: MessagesState) -> str:
    last_msg = state["messages"][-1]
    
    if hasattr(last_msg, "tool_calls") and last_msg.tool_calls:
        return "tools"
    else:
        return END

def build_react_graph(model, tools):
    
    model_with_tools = model.bind_tools(tools)
    tool_node = ToolNode(tools)
    
    graph = StateGraph(MessagesState)
    
    graph.add_node("agent", make_agent_node(model_with_tools))
    graph.add_node("tools", tool_node)
    
    graph.set_entry_point("agent")
    graph.add_edge("tools", "agent")
    graph.add_conditional_edges("agent", route_after_agent)
    
    return graph.compile()



model = ChatAnthropic(
    model="deepseek-v4-flash",
    api_key=os.getenv("DEEPSEEK_API_KEY"),
    base_url="https://api.deepseek.com/anthropic"
)

tools = [get_current_time, calculator]

app = build_react_graph(model, tools)

user_msg = {
    "role": "user",
    "content": "计算 123 * 456 然后告诉我现在几点",
}

result = app.invoke({
    "messages": [user_msg]
})

def print_result(result: dict) -> None:
    """Pretty-print LangGraph invoke 结果中的 messages。"""
    for m in result["messages"]:
        role = type(m).__name__  # HumanMessage / AIMessage / ToolMessage

        if role == "HumanMessage":
            print(f"\n{'─'*60}")
            print(f"[👤 USER]")
            print(f"  {m.content}")
            print(f"{'─'*60}")

        elif role == "AIMessage":
            content = m.content
            if isinstance(content, list):
                # Anthropic 格式：content 是 block 列表
                for b in content:
                    if b["type"] == "thinking":
                        text = b["thinking"].strip()
                        print(f"\n[💭 THINKING]")
                        for line in text.split("\n"):
                            print(f"  \033[2m{line}\033[0m")
                    elif b["type"] == "text":
                        print(f"\n[🤖 RESPONSE]")
                        print(f"  {b['text']}")
                    elif b["type"] == "tool_use":
                        print(f"\n[🔧 TOOL CALL] {b['name']}({b['input']})")
            else:
                print(f"\n[🤖 RESPONSE]")
                print(f"  {content}")

        elif role == "ToolMessage":
            print(f"  └─ 📋 {m.name} → {m.content.strip()}")

    print(f"\n{'─'*60}")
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
        if len(val_repr) > 200:
            val_repr = val_repr
        print(f"  .{k}: {val_repr}")

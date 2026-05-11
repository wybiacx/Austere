# Task02: 接入真实 LLM + ToolNode

## 目标

把 Task01 的 mock 函数替换为真实组件：用 langchain 的 `ChatOpenAI` 调真实 LLM，用 LangGraph 内置的 `ToolNode` 执行工具。跑一个真正能算数、能查时间的 agent。

## 新概念

### 1. ChatOpenAI（langchain 的 LLM 封装）

LangGraph 期望的 chat model 接口来自 `langchain-core`。你现有的 DeepSeek/OpenRouter 都是 OpenAI 兼容 API，可以直接用 `langchain-openai` 的 `ChatOpenAI` 对接：

```python
from langchain_openai import ChatOpenAI

model = ChatOpenAI(
    model="deepseek-chat",          # DeepSeek 模型名
    api_key="...",                  # 你的 DEEPSEEK_API_KEY
    base_url="https://api.deepseek.com/v1",  # DeepSeek 的 base URL
)
```

OpenRouter 方式：

```python
model = ChatOpenAI(
    model="openai/gpt-4.1",         # 或其他 OpenRouter 支持的模型
    api_key="...",                  # 你的 OPENROUTER_API_KEY
    base_url="https://openrouter.ai/api/v1",
)
```

### 2. bind_tools — 把工具绑定到模型

LangChain 的 chat model 有 `bind_tools()` 方法，把工具 schema 传给模型，每次调用自动带上 tools 参数：

```python
model_with_tools = model.bind_tools(tools)
# 之后调用 model_with_tools.invoke(messages)，返回的 AIMessage 里自动包含 tool_calls
```

`tools` 是 langchain tool 对象列表，你可以直接用 Pydantic 定义，也可以按 OpenAI function-calling 格式的 dict 传入（后者更接近你现有 `ToolRegistry` 的 schemas）。

### 3. ToolNode — LangGraph 内置的工具执行节点

你在 Task01 手写了 `tools_node`。LangGraph 提供了现成的 `ToolNode`：

```python
from langgraph.prebuilt import ToolNode

tool_node = ToolNode(tools)   # 自动读取 AIMessage.tool_calls → 执行 → 生成 ToolMessage
```

`ToolNode` 内置了错误处理和并行执行，不需要手动写 `for tc in tool_calls` 的逻辑。

## 你需要用到的组件

```bash
uv add langchain-openai langchain-core
```

（`langgraph` 已经装了，`langchain-core` 是它的依赖应该也已经在了）

```python
from langchain_openai import ChatOpenAI
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from typing import TypedDict, Annotated
import os
from dotenv import load_dotenv
```

## 任务要求

写一个 `stu_02_real_llm.py`，用真实 LLM + ToolNode 完成 ReAct 循环。

### 1. 定义工具

用 Python 函数 + 类型注解定义至少 2 个工具。LangChain 提供 `@tool` 装饰器把函数转成 langchain tool：

```python
from langchain_core.tools import tool

@tool
def calculator(expression: str) -> str:
    """安全的数学计算器。expression 参数为数学表达式字符串。"""
    # 只允许数字和运算符，用 eval 计算
    import re
    ...
    result = eval(expression, {"__builtins__": {}}, {})
    return str(result)

@tool
def get_current_time() -> str:
    """获取当前 UTC 时间。"""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
```

`@tool` 装饰器会自动从函数签名和 docstring 提取 tool schema（name, description, parameters）。

### 2. 定义 State

这次 State 可以更简单。LangGraph 提供了 `MessagesState` 的快捷方式，等价于：

```python
class MessagesState(TypedDict):
    messages: Annotated[list, add_messages]
```

你可以直接用 `MessagesState`，如果你的 State 不需要额外字段。

### 3. 定义 agent_node

```python
def agent_node(state, model_with_tools):
    response = model_with_tools.invoke(state["messages"])
    return {"messages": [response]}
```

### 4. 定义路由函数

```python
def route_after_agent(state):
    last_msg = state["messages"][-1]
    if hasattr(last_msg, "tool_calls") and last_msg.tool_calls:
        return "tools"
    return END
```

### 5. 构建图并运行

```python
graph = StateGraph(MessagesState)
graph.add_node("agent", agent_node)
graph.add_node("tools", ToolNode(tools))  # 用 LangGraph 内置的
graph.set_entry_point("agent")
graph.add_edge("tools", "agent")
graph.add_conditional_edges("agent", route_after_agent)
app = graph.compile()

result = app.invoke({
    "messages": [{"role": "user", "content": "计算 123 * 456 然后告诉我现在几点"}]
})
```

## 与 Task01 的对比

| 概念 | Task01（mock） | Task02（真实） |
|---|---|---|
| LLM | `agent_node` 硬编码返回 | `ChatOpenAI` 真实调用 |
| 工具执行 | 手写 `tools_node` | LangGraph 内置 `ToolNode` |
| 工具定义 | 手写 dict schema | `@tool` 装饰器自动生成 |
| 循环结构 | 相同 | 相同 |
| State | `AgentState`（含 iteration） | 直接用 `MessagesState`（更简洁） |

## 关键点

1. **`model_with_tools.invoke()` 是同步的**（与 `ainvoke` 区分）。Task01 用了 `app.invoke()`，这里保持一致。
2. **`ToolNode` 自动处理工具结果** — 你不需要手动读 `tool_calls` 然后 dispatch。
3. **API key 从环境变量读取**，用 `load_dotenv()` 加载 `.env` 文件。

## ⚠️ 关于 thinking 模型（2026-05-10 踩坑记录）

**DeepSeek thinking 模型（`deepseek-v4-flash`、`deepseek-reasoner` 等）不能直接用 `ChatOpenAI`**。

原因：thinking 模型返回 `reasoning_content`（推理过程），且 DeepSeek API 强制要求下一轮请求中把上一轮的 `reasoning_content` 原样带回。但 LangChain 的 `ChatOpenAI` 封装不认识这个 DeepSeek 扩展字段，会直接丢弃它。第二轮 API 调用就会 400：

```
The `reasoning_content` in the thinking mode must be passed back to the API.
```

**如果你非要用 thinking 模型**，走 Anthropic 兼容端口 + `ChatAnthropic`（Anthropic 协议原生支持 thinking block，LangChain 正确处理序列化）：

```python
from langchain_anthropic import ChatAnthropic

model = ChatAnthropic(
    model="deepseek-v4-flash",
    api_key=os.getenv("DEEPSEEK_API_KEY"),
    base_url="https://api.deepseek.com/anthropic",
)
```

或者最简单的方案：**用非 thinking 模型**，如 `deepseek-chat`，完全没有这个问题。

> 这是 `tech_02_real_llm.py` 故意留下的爆炸现场 — 把 model 改成 `deepseek-v4-flash` 即可复现。

## 预期行为

模型应该：
- 调用 `calculator` 工具计算 `123 * 456`
- 调用 `get_current_time` 获取当前时间
- 输出包含两种 ToolMessage 和最终文本回复的 messages 列表

## 自检

- [ ] 导入了 `langchain_openai`、`langgraph.prebuilt.ToolNode`
- [ ] 至少定义了 2 个 `@tool`
- [ ] 用了 `model.bind_tools(tools)`
- [ ] 用了 `ToolNode(tools)` 替代手写 tools_node
- [ ] 图结构正确编译并跑通
- [ ] 输出包含真实的 tool call 和 tool result

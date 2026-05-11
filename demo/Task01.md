# Task01: 第一个 StateGraph — 模拟 ReAct 循环

## 目标

用 LangGraph 的 `StateGraph` 搭建一个模拟的 ReAct 循环，**不接真实 LLM**，只用 mock 函数理解图的构建和执行。

最终你会得到一个可运行的图，它模拟了 2 轮 tool call 后结束的 agent 行为。

## 你需要用到的 LangGraph 组件

```python
from typing import TypedDict, Annotated
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
```

### State 定义方式

```python
class AgentState(TypedDict):
    messages: Annotated[list, add_messages]  # add_messages 是 LangGraph 内置的合并策略
    iteration: int
```

`Annotated[list, add_messages]` 的意思是：当你从节点返回 `{"messages": [new_msg]}` 时，LangGraph 会自动把它 **追加** 到现有列表上，而不是覆盖。

### StateGraph 构建

```python
graph = StateGraph(AgentState)

graph.add_node("agent", agent_node)
graph.add_node("tools", tools_node)

graph.set_entry_point("agent")

graph.add_conditional_edges("agent", route_after_agent)
graph.add_edge("tools", "agent")

app = graph.compile()
```

### 执行

```python
result = app.invoke({"messages": [user_message], "iteration": 0})
```

## 任务要求

写一个 `stu_01_react_loop.py`，实现以下图结构：

```
[agent] ──(有 tool_calls?)──► [tools] ──► [agent] ──(没有 tool_calls?)──► END
```

### 你需要实现的三个函数

#### 1. `agent_node(state: AgentState) -> dict`

Agent 节点。根据当前 iteration 决定行为：

- iteration 0: 返回一条 assistant 消息 + 一个 tool_call (调用 `calculator`, 参数 `"2+3"`)
- iteration 1: 收到工具结果后，返回最终文本 `"答案是5"`
- 其他: 返回 `"我结束了"`

**消息格式参考**（你现有代码里 `MemoryBuffer` 就是存这些的，LangGraph 也一样）：

```python
# 纯文本消息
{"role": "assistant", "content": "答案是5"}

# 带 tool_call 的消息
{
    "role": "assistant",
    "content": None,
    "tool_calls": [
        {"id": "call_1", "name": "calculator", "args": {"expression": "2+3"}}
    ]
}

# tool 执行结果消息 (这个是 tools_node 生成的)
{
    "role": "tool",
    "tool_call_id": "call_1",
    "content": "5"
}

# 用户消息
{"role": "user", "content": "2+3 等于多少？"}
```

#### 2. `tools_node(state: AgentState) -> dict`

工具执行节点。从最后一条消息中读取 `tool_calls`，为每个 tool_call 生成一条 `role: "tool"` 的回复。

- 如果 tool name 是 `"calculator"`: 用 `eval(args["expression"])` 计算结果，返回 `str(结果)`
- 其他: 返回 `"unknown tool"`

#### 3. `route_after_agent(state: AgentState) -> str`

路由函数。检查最后一条消息是否包含 `tool_calls`：

- 有 tool_calls → 返回 `"tools"`
- 没有 → 返回 `END`（注意 `END` 是从 `langgraph.graph` 导入的常量）

### 主流程

1. 构造 `StateGraph`
2. 添加 `agent` 和 `tools` 两个节点
3. 设置入口为 `agent`
4. 从 `agent` 添加条件边
5. 从 `tools` 添加普通边 → 回 `agent`
6. `compile()` 并 `invoke()`，传入初始用户消息
7. 打印 `result["messages"]`

## 预期输出

```
[
  HumanMessage(content='2+3 等于多少？'),
  AIMessage(content=None, tool_calls=[{'id': 'call_1', 'name': 'calculator', 'args': {'expression': '2+3'}}]),
  ToolMessage(content='5', tool_call_id='call_1'),
  AIMessage(content='答案是5'),
]
```

## 提示

- 用户消息直接用 `{"role": "user", "content": "..."}` 格式即可，LangGraph 内部会转成对应的 Message 对象
- `add_messages` 会自动处理消息合并，你只需要在节点返回 `{"messages": [单条消息]}` 就行
- `iteration` 这个字段你自己在 `agent_node` 里手动 +1
- 注意 `eval` 只用来计算 `2+3` 这种简单表达式，实际项目不要这样用

## 自检

- [ ] 图只有一个循环回路：agent → tools → agent
- [ ] agent 在没有 tool_calls 时返回 END
- [ ] iteration 在 agent_node 中递增
- [ ] 打印的 messages 长度 = 4（user, assistant+tool_call, tool_result, assistant+text）

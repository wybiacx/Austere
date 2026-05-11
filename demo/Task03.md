# Task03: Plan-Solve 图 — 多阶段线性流程 + 扩展 State

## 目标

构建一个三阶段的 Plan-Solve agent：**Plan → Execute → Summarize**。这次的核心新概念：

1. **State 不只存 messages** — 在节点间传递结构化中间数据（plan、execution_report）
2. **每个节点有不同的 system prompt** — 不再是一个通用的 agent_node
3. **线性图拓扑** — 不再是循环，而是一条流水线

## 你现有的参照

你主项目里的 `AusterePlanSolve` 就是干这个的：3 个独立的 `MemoryBuffer`，Planner 输出 `<plan>` + `<step>`，Executor 写 `<execution>` 报告，Summarizer 合成 `<summary>`。这次用 LangGraph 重写同样的逻辑，State 替代多个 MemoryBuffer。

## 图结构

```
[planner] ──► [executor] ──► [summarizer] ──► END
   │               │                │
   │ 工具调用？     │ 工具调用？      │ (纯文本，无工具)
   │ YES → 循环    │ YES → 循环     │
   │ NO  → 继续    │ NO  → 继续     │
```

planner 和 executor 各自有工具可用（可能调用工具来收集信息），所以它们各自是一个小 ReAct 循环。但这些循环的"终结"不是 END，而是**各自内部的判断**——当 planner 认为计划够了就输出 plan，当 executor 认为步骤都做完了就写入 `<done/>`。

## 新概念

### 1. 扩展 State

这次 State 不只用 `messages` 存放对话历史，还需要传递中间产物：

```python
class PlanSolveState(TypedDict):
    messages: Annotated[list, add_messages]
    plan: str                          # planner 输出的计划
    execution_report: str              # executor 输出的执行报告
    final_summary: str                 # summarizer 输出的最终答案
```

每个节点读取上游写好的字段，产出自己的结果写入下游需要的字段。

### 2. 每个节点有独立的 system prompt

不再共用 `MessagesState` 的 messages。你需要为每个节点注入不同的 role 上下文。两种方式：

**方式 A — 在节点内部 prepend system message**（简单直接）：
```python
def planner_node(state: PlanSolveState) -> dict:
    system_msg = {"role": "system", "content": "你是一个规划专家。先分析任务，制定步骤计划..."}
    user_msg = {"role": "user", "content": state["messages"][0]["content"]}
    response = model.invoke([system_msg, user_msg])
    return {"plan": response.content, "messages": [response]}
```

**方式 B — 直接用 `SystemMessage` 对象**：
```python
from langchain_core.messages import SystemMessage

response = model.invoke([SystemMessage(content="..."), *state["messages"]])
```

> **与 Task02 的关键区别**：Task02 的 agent_node 直接把 `state["messages"]` 传给模型。这里你需要**自己构造传给模型的消息列表**（加上 system prompt），而不是用 state 里的 messages 历史。

### 3. 线性图 + 末端节点

planner → executor → summarizer 是直线。用普通的 `add_edge` 串联，`set_entry_point` 设 planner。summarizer 之后不需要条件边（它不调工具），直接 `add_edge("summarizer", END)`。

## 任务要求

写 `stu_03_plan_solve.py`，实现上述三阶段 agent。

### 结构

```
planner_node  →  executor_node  →  summarizer_node
   (可能调工具)      (可能调工具)        (纯文本)
```

### planner_node

- system prompt 要求：分析用户任务，输出一个 `<plan>` 包含多个 `<step>`
- 可能需要调用 `calculator` 或 `get_current_time` 来收集前置信息，所以 planner 绑定了工具
- 循环逻辑：如果有 tool_calls → 执行工具 → 回到 planner；否则提取 plan 内容 → 走到 executor

提示：planner 的循环本质就是一个小 ReAct。你可以复用 Task02 的 `route_after_agent` 模式。

### executor_node

- system prompt 要求：接收 plan，逐步执行每个 step，用工具完成计算，最后输出 `<execution>` 报告，最后一行写 `<done/>`
- 也绑定工具
- 循环逻辑同上，终止条件是输出中包含 `<done/>`（或者无 tool_calls 且内容中包含执行结果）

### summarizer_node

- system prompt 要求：接收 plan + execution_report，合成最终答案
- **不绑工具**，纯生成，输出后直接 END

### 主流程

1. 构造 `StateGraph(PlanSolveState)`
2. 添加 `planner`、`executor`、`summarizer` 三个节点
3. 从 planner 条件边到 tools，tools → planner；planner 无 tool_calls 时 → executor
4. executor 同理：条件边到 tools，无 tool_calls 时 → summarizer
5. summarizer → END

### 简化提示

如果你觉得三个节点各自配工具循环太繁琐，可以先做一个**简化版**：planner 和 executor 不调工具，直接根据 prompt 生成文本，sequential 顺序执行。

```
planner_node(生成计划) → executor_node(假装执行) → summarizer_node(总结)
```

简化版的目标是验证 State 字段传递和线性图结构，工具循环可以后续再加。

### 图拓扑

```
                          ┌───────────┐
                          │  planner  │
                          └─────┬─────┘
                                │
                    有 tool_calls?
                     ┌─────┴─────┐
                     │YES         │NO
                     ▼            ▼
                ┌────────┐  ┌──────────┐
                │ tools  │  │ executor │
                └───┬────┘  └─────┬─────┘
                    │             │
                    │   有 tool_calls?
                    │    ┌─────┴─────┐
                    │    │YES         │NO
                    │    ▼            ▼
                    │ ┌───────┐  ┌───────────┐
                    │ │ tools │  │summarizer │──► END
                    │ └───┬───┘  └───────────┘
                    │     │
                    └──► planner
```

## 自检

- [ ] State 包含 `plan`、`execution_report` 字段
- [ ] 每个节点有自己的 system prompt
- [ ] planner → executor → summarizer 顺序执行
- [ ] 每个需要工具的节点有自己的条件边循环
- [ ] summarizer 之后走到 END
- [ ] 最终结果包含 plan + execution_report + final_summary

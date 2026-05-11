# Task04: Reflection 图 — 计数器驱动的循环

## 目标

构建一个 Generate → Critique → Improve 的 Reflection agent。核心新概念：

1. **计数器驱动的循环** — 不再是 tool_calls 决定循环，而是 `round < max_rounds` 的状态判断
2. **节点间的批评-改进流水线** — critic 输出具体问题，improver 针对性修复

## 你现有的参照

主项目里的 `AustereReflection`：Generator 生成 `<answer>`（含 `<reasoning>` + `<response>`），Critic 从 accuracy/completeness/logic/precision 四个维度审查并输出 `<critique>`，Improver 逐一处理并输出最终 `<answer>`（含 `<changes>` + `<response>`），循环 `reflection_rounds` 轮。

## 图结构

```
[generator] ──► [critic] ──► [improver]
                                │
                      round < max_rounds?
                      ┌─────┴─────┐
                      │YES         │NO
                      ▼            ▼
                   [critic]       END
```

generator 只执行一次。critic → improver 循环 N 轮。每轮 improver 输出新 answer，critic 再次审视。

## 新概念

### 1. State 用计数器控制循环

```python
class ReflectionState(TypedDict):
    messages: Annotated[list, add_messages]
    round: int           # 当前轮次
    max_rounds: int      # 总轮数（invoke 时传入）
```

### 2. 计数器路由函数

跟 tool_calls 路由不同，这次根据计数器判断：

```python
def route_after_improver(state: ReflectionState) -> str:
    if state["round"] < state["max_rounds"]:
        return "critic"
    return END
```

### 3. 节点需要递增计数器

```python
def improver_node(state: ReflectionState) -> dict:
    # ... 改进逻辑 ...
    return {
        "messages": [response],
        "round": state["round"] + 1,   # ← 每次通过 improver，计数器 +1
    }
```

这与 Task01 的 `iteration` 字段类似，但这次计数器直接控制图的循环终止。

### 4. 节点职责

**generator_node** — 接收用户任务，输出结构化答案：
```
<answer>
  <reasoning>推理过程</reasoning>
  <response>最终回答</response>
</answer>
```

**critic_node** — 审视当前答案，从以下维度输出批评：
- accuracy: 事实是否准确
- completeness: 是否覆盖了全部问题
- logic: 推理是否自洽
- clarity: 表达是否清晰

输出格式：
```
<critique>
  <accuracy>问题...</accuracy>
  <completeness>问题...</completeness>
  <logic>问题...</logic>
  <clarity>问题...</clarity>
</critique>
```

**improver_node** — 根据批评改进答案：
```
<answer>
  <changes>基于批评做了哪些修改</changes>
  <response>改进后的最终回答</response>
</answer>
```

## 任务要求

写 `stu_04_reflection.py`，实现上述 Reflection agent。

### 你需要实现的

1. **三个节点**：`generator_node`、`critic_node`、`improver_node`
2. **一个计数器路由**：`route_after_improver`
3. **State 定义**：包含 `messages`、`round`、`max_rounds`

### 提示

- 每个节点需要不同的 system prompt（类似 Task03）
- 可以用 `state["messages"]` 作为统一的对话历史，每次节点调用 append 自己的输出
- generator 输出后用 `add_edge` 直接走到 critic
- critic 输出后用 `add_edge` 直接走到 improver
- improver 之后用 `add_conditional_edges` → 计数器路由
- 不需要工具绑定（简化版），纯文本生成
- `max_rounds` 在 `invoke` 时传入，比如设 2 轮

### 简化建议

不需要绑工具。三个节点都是 `model.invoke(state["messages"])`，区别只在于 system prompt。如果你想让模型先思考再回答，可以给 `ChatAnthropic` 或思考模型（你有 deepseek-v4-flash）——它自动会输出 thinking block。

## 与 Task03 的对比

| | Task03 (Plan-Solve) | Task04 (Reflection) |
|---|---|---|
| 拓扑 | 线性流水线 + 工具子循环 | 单次入口 + 计数器循环 |
| 循环驱动 | `hasattr(last, "tool_calls")` | `state["round"] < state["max_rounds"]` |
| 消息管理 | 三个独立 message key | 一个 `messages` 流 |
| 阶段间数据传递 | 注入 user message | 通过 `messages` 自然流动 |

## 自检

- [ ] State 包含 `round` 和 `max_rounds` 字段
- [ ] generator → critic → improver 顺序
- [ ] improver 之后根据 `round < max_rounds` 决定回 critic 还是 END
- [ ] improver_node 返回 `"round": state["round"] + 1`
- [ ] 三个节点有各自不同的 system prompt
- [ ] 不绑工具，纯文本生成

# v2 架构设计（方向性）

这篇是写 v2 第一行代码之前，先把"边界画在哪里"这件事讲清楚，方便对齐。
它不是规范文档，也不是 API 文档。

它接在 `doc/v2_direction.md` 后面：

- `v2_direction.md`：v2 想解决什么问题、整体态度是什么。
- 这一篇：既然方向定了，代码该怎么切层、抽象的边界划在哪里。

两篇互补，不重复。

---

## 1. 当前代码里看得见的具体问题

直接对着 v1 的代码讲，不泛泛而谈。

### 1.1 同一段编排被复制了 6 次

每个 austere agent 都同时实现了 `run`（非流式）和 `run_stream`（流式）两份代码：

- `AustereReAct.run` 对 `run_stream`：`core/agent/austere_react.py:54-93` 对 `:95-163`
- `AusterePlanSolve`：3 个 phase × 2 份 = 6 份
- `AustereReflection`：同样 6 份

每一份都在做同一件事：

```
循环：
  从 LLM 收输出（一次性 或 流式 chunks）
  拼成一条 assistant 消息
  存进 memory
  如果模型要调工具 → 走 approval → 执行 → 把结果存回 memory
  否则结束
```

流式和非流式的区别只是"输出怎么收"，不是"流程怎么走"。v2 应该只有一份编排实现。

### 1.2 phase 被写死成 Python 方法

Plan-Solve 把"计划 → 执行 → 总结"三步写成 `_plan` / `_executor` / `_summarize`
三个方法，直接用函数调用串起来。Reflection 也是这样。

直接后果：

- 想把 Plan-Solve 和 Reflection 组合成"计划 →（生成 → 批评 → 改进）→ 总结"做不到。
- 某个 phase 失败想跳到 fallback，没有切换点。
- 想统计 phase 级别的耗时和 token，也没办法 —— phase 在代码里根本不存在。

### 1.3 MemoryBuffer 一个类干了五件事

`core/memory/buffer.py` 里的 `MemoryBuffer` 同时管：system prompt、消息存储、
token 计数、裁剪、usage 更新。几个具体问题：

- `_prune` 是在 `update_usage` 里被动触发的。`update_usage` 接到的是**上一次
  请求已经返回的** `total_tokens` —— 也就是说，超长上下文已经被发出去了，裁剪
  才发生。对单次超长请求等于没保护。
- system prompt 跟消息存储绑死。每个 phase 都得 `new MemoryBuffer(prompt)`，
  没法共享底层消息。
- 工具结果直接作为字符串塞进消息列表，没法外置成 artifact。

### 1.4 工具结果只剩一个字符串

`ToolRegistry.execute`（`core/tools/base.py:40-51`）永远 `return str(result)`。
stderr、退出码、结构化结果、二进制输出全部被 `str()` 拍平。

MCP 那边稍好 —— `MCPToolManager.execute`（`core/mcp/client.py:153-174`）内部
区分了 `result.isError`，但出口仍然是字符串。

### 1.5 权限只是一个布尔位

工具注册时的权限信息只有 `requires_approval: bool`
（`core/tools/base.py:23-28`、`core/mcp/client.py:92-102`）。

- 没有 risk 等级 —— "读时间"和"跑 bash"在权限模型里没区别。
- 没有 scope —— 哪些路径能写、哪些命令禁掉，都散在每个工具实现内部。
- 没有结构化审计 —— 只有 stderr 日志。

### 1.6 没有"一次运行"这个对象

`agent.run(prompt)` 是一次孤立的函数调用：没有 run id，没有 trace，
不能中断、不能恢复。事件回调是个简陋的 `on_event(phase: str, type: str, detail: str)`
—— 三个字符串拼起来。

---

## 2. v2 怎么分层

```
app / tui                              ← 现在已经是干净的层，不动
─────────────────────────
agents          ReAct / PlanSolve / Reflect 的薄壳
─────────────────────────
orchestration   Graph / Node / Edge / Router
─────────────────────────
runtime         Run / Step / Event / Trace
─────────────────────────
context         MemoryStore / ContextBuilder / Window / Artifact
─────────────────────────
tools           Definition / Provider / Policy / Executor / Result
─────────────────────────
llm             沿用 v1
```

几句话讲清楚：

- **runtime 是最底层**。它只知道"一次 LLM 调用 + 一次 tool 执行 = 一个 Step"，
  不知道 ReAct，也不知道 PlanSolve。
- **orchestration 把若干 Step 拼成 Graph**。它知道 node 之间怎么走，但不
  知道具体业务长什么样。
- **agents 是最薄的一层**。每个 agent 就是"一组预置的 Graph 配置 + 默认 prompt"。
  把整个 `agents/` 删掉，runtime 和 orchestration 还能用。
- **context 和 tools 是横向能力**。runtime 和各种 node 都会用到。

---

## 3. 几个核心抽象

下面每个抽象先一句"为什么需要它"，再放代码。

### 3.1 Run —— 把"一次运行"变成对象

v1 里 `agent.run(prompt)` 是一次性的函数调用。v2 想让"一次运行"本身成为一个
可以存档、可以恢复的对象。

```python
@dataclass
class Run:
    id: str
    graph: Graph
    state: RunState                # 可变的运行状态
    memory: MemoryStore            # 跨 step 持续保存的消息和工具结果
    policy: PolicySet
    events: AsyncIterator[Event]   # 用 typed event 代替字符串回调
    tracer: Tracer
```

`Run` 是可以序列化的（`state` + `memory` + 当前进度）。
有了这个，才能做断点恢复、回放、把一次运行存档之类的事。

### 3.2 Step —— 一次"想了或做了点什么"

```python
@dataclass
class Step:
    id: str
    node_id: str
    inputs: ContextWindow
    output: StepOutput             # 文本 / 工具调用 / reasoning / artifact
    usage: Usage
    duration_ms: int
    events: list[Event]
```

非流式 = 一个完整的 Step 直接返回；
流式 = 同一个 Step 在完成之前就开始 yield event。

对调用方来说**代码是同一份**。这就是 v2 砍掉 6 倍重复的关键。

### 3.3 Node —— 编排里的一格

```python
class Node(Protocol):
    id: str
    async def run(self, ctx: NodeContext) -> NodeResult: ...
```

内置几种 node：

| 类型 | 干什么 |
|---|---|
| `LLMNode` | 调一次 LLM，把 chunks 拼成 assistant 消息（v1 那 6 份重复都收敛到这里） |
| `ToolNode` | 执行一组 tool_calls，走 policy → approval → executor |
| `RouterNode` | 看 RunState 决定下一个去哪个 node |
| `HumanNode` | 中断，等外部输入（clarification / approval 都走这里） |
| `SubGraphNode` | 嵌一个子 graph，可以做"把 agent 当工具用" |

`LLMNode` 内部大概长这样：

```python
async def run(self, ctx):
    chunks = []
    async for chunk in self.llm.stream(ctx.window, ctx.tools):
        chunks.append(chunk)
        ctx.emit(chunk_to_event(chunk))   # 上层愿意订阅就消费，不订阅就没事
    return assemble_step(chunks)          # 装配逻辑只有这一份
```

不需要再写一份"非流式"实现 —— 上层不订阅 event 就相当于非流式。

### 3.4 Graph —— 编排本身

```python
class Graph:
    nodes: dict[str, Node]
    edges: list[Edge]              # (起点, 终点, 触发条件)
    entry: str
```

举例：

- ReAct = `LLMNode → RouterNode（有 tool_calls? → ToolNode → LLMNode : 结束）`
- PlanSolve = `LLMNode(plan) → LLMNode(executor，配 ToolNode 循环) → LLMNode(summarize)`
- Reflection = `LLMNode(gen) → [LLMNode(critic) → LLMNode(improve)] × N`

**Graph 是数据，不是继承。** v2 的 ReAct 就是一个返回 `Graph` 的函数，没有继承层级。

### 3.5 MemoryStore 和 ContextBuilder —— 把"记住什么"和"给模型看什么"分开

```python
class MemoryStore:
    """所有消息、工具结果、artifact 的真实存储。"""
    def append(self, item: MemoryItem) -> ItemId: ...
    def get(self, id: ItemId) -> MemoryItem: ...
    def items(self, *, kind: ItemKind | None = None) -> Iterator[MemoryItem]: ...

class ContextBuilder(Protocol):
    """每次 LLM 调用之前，从 MemoryStore 里挑出这次要发给模型的内容。"""
    async def build(self, store: MemoryStore, node: Node, state: RunState) -> ContextWindow: ...

@dataclass
class ContextWindow:
    messages: list[Message]
    tools: list[ToolSchema] | None
    estimated_tokens: int
    truncation_report: TruncationReport | None
```

可以有几种 builder：

- `FullHistoryBuilder`：把所有消息原样投回去（等于 v1 的行为）。
- `SystemPlusRecent(n)`：system prompt + 最近 n 条。
- `SummarizingBuilder`：老消息合并成摘要再投回。
- `RetrievalBuilder`：按 query 检索相关历史。

**关键差别**：裁剪发生在 `build` 阶段（发请求之前），不在 `update_usage` 阶段
（请求已经返回）。这样超长请求才真正发不出去。

### 3.6 工具层

```python
@dataclass
class ToolDefinition:
    name: str
    description: str
    schema: dict
    risk: RiskLevel                # safe / writes_fs / runs_code / network / dangerous
    provider: str                  # "local" / "mcp:safe" / "mcp:filesystem" / ...

class ToolProvider(Protocol):
    def list(self) -> list[ToolDefinition]: ...
    async def invoke(self, name: str, args: dict, ctx: InvocationContext) -> ToolResult: ...

@dataclass
class ToolResult:
    status: Literal["ok", "error", "denied", "timeout"]
    text: str                      # 给模型看的，可能被截断
    data: Any | None               # 结构化结果
    artifacts: list[ArtifactRef]   # 大输出外置后留下的引用
    exit_code: int | None
    duration_ms: int
    metadata: dict
```

权限判断走 `PolicySet`：

```python
class PolicySet:
    def decide(self, inv: Invocation, state: RunState) -> PolicyDecision:
        ...   # ALLOW / DENY / REQUIRE_APPROVAL(reason)
```

policy 可以从配置文件来，也可以用 Python 装配。**但判断点只有一处**：
`ToolExecutor.execute()` 在调 provider 之前先问 policy。

MCP server 自己不再带 `approval_required_tools` 这种字段 —— MCP 只声明能干什么，
能不能让它干，由 runtime 说了算。

### 3.7 事件改成有类型的

v1 的 `on_event(phase, type, detail)` 三个字符串太松。v2 改成：

```python
class Event(BaseModel):
    run_id: str
    step_id: str
    node_id: str
    kind: EventKind                # 枚举
    payload: dict
    ts: float
```

`EventKind` 是枚举：`thinking_delta` / `text_delta` / `tool_call_started` /
`tool_call_completed` / `tool_denied` / `approval_required` /
`node_started` / `node_completed` / `phase_transition` / ...

TUI 那边只需要订阅 event 流，按 `kind` 走 switch。v1 的 `on_event` 在
`tui/events.py` 里做一次适配就行。

---

## 4. 几个关键取舍

| 选择 | 理由 |
|---|---|
| **自己写最小 graph 引擎**，不引入 LangGraph | 这是个 learning project；LangGraph 的 message-channel 模型跟 typed event 这条路线对不上 |
| **所有 LLM 调用都走 stream**，非流式靠上层不订阅实现 | 直接干掉 v1 那 6 份重复 |
| **Memory 和 Context 强制分开** | 才能支持多种上下文策略，才能在请求发出前真的裁剪 |
| **Approval 集中到 PolicySet** | MCP server 默认不可信，权限判断不能散落 |
| **工具结果用结构化 `ToolResult`** | `str(result)` 是一次性损失，结构化之后才有 artifact 可言 |
| **Run 先存内存**，schema 先设计干净，不急着上 DB | 存储后置，证明 schema 干净再说 |
| **Python API 优先，YAML 只在 policy 那一层用** | 编排是代码，权限是配置，分工清楚 |
| **不为 v1 做兼容层** | v1 austere 冻结成 learning 样例，兼容会污染 v2 抽象 |

---

## 5. 目标目录长什么样（最终形态）

这是 v2 全部走完之后的样子，**不是 M0 一次性建完**。M0 只建 `runtime/` /
`orchestration/` / `tools/` 的最小子集。

v1 的 `core/` 完全不动，作为 learning baseline 冻结。`core_v2/` 和它**互不引用**
—— 要么并存，要么 v2 成熟后整体替换。

```
core_v2/
├── runtime/                  # 运行时
│   ├── run.py                # Run, RunState（可序列化）
│   ├── step.py               # Step, StepOutput, Usage
│   ├── event.py              # Event, EventKind
│   └── tracer.py             # 结构化 trace
│
├── orchestration/            # graph 引擎
│   ├── graph.py              # Graph, Edge
│   ├── engine.py             # 跑 graph：推进 node、传 state
│   ├── node.py               # Node 接口, NodeContext, NodeResult
│   └── nodes/
│       ├── llm_node.py       # ★ 唯一一份流式装配逻辑
│       ├── tool_node.py
│       ├── router_node.py
│       ├── human_node.py     # clarification / approval
│       └── subgraph_node.py
│
├── context/
│   ├── memory_store.py       # MemoryStore, MemoryItem
│   ├── window.py             # ContextWindow, TruncationReport
│   ├── builders/             # 几种上下文构造策略
│   │   ├── base.py
│   │   ├── full_history.py
│   │   ├── recent.py
│   │   └── summarizing.py
│   └── artifacts/            # 大输出外置
│       ├── store.py
│       └── backends/         # 内存 / 文件 / 对象存储
│
├── tools/
│   ├── definition.py         # ToolDefinition, RiskLevel
│   ├── result.py             # ToolResult
│   ├── invocation.py
│   ├── executor.py           # ToolExecutor：policy → provider → audit
│   ├── policy/               # ★ 唯一权限判断点
│   │   ├── set.py
│   │   ├── rules.py
│   │   └── loader.py         # YAML / Python
│   └── providers/
│       ├── base.py
│       ├── local.py          # 进程内，复用 core/tools/*
│       └── mcp.py            # 包装 MCPToolManager，剥掉 approval 字段
│
├── llm/
│   └── adapter.py            # 沿用 v1，只做一层适配
│
└── agents/                   # 薄壳：每个 agent 就是一个返回 Graph 的函数
    ├── react.py
    ├── plan_solve.py
    └── reflection.py

app/
├── repl.py        # v1 入口，保留
├── repl_v2.py     # v2 入口（成熟后合并）
├── runtime_v2.py  # 从 CLI 参数装配 Run
└── ...

tui/
├── events.py      # v1 保留
├── events_v2.py   # 订阅 typed Event，按 kind 渲染
└── ...

tests/
├── agent/ tools/ mcp/ llm/ tui/   # v1 测试保留
└── v2/                            # v2 测试，按 core_v2/ 镜像

doc/
├── v2_direction.md
├── v2_architecture.md     # 本文
└── v2_node_catalog.md     # 每个内置 node 的行为约定（M0 之后再补）
```

几条结构上的约定：

- **依赖只能从上往下**：runtime 不知道 graph，orchestration 不知道 agent，
  agents 只装配 graph。一旦出现反向依赖，说明抽象切错了。
- **权限只在 `tools/policy/` 里判**。MCP 和 local provider 都只声明能力，
  不带 `approval_required_tools` 这种字段。
- **流式装配只在 `nodes/llm_node.py` 一处**。v1 那 6 份重复全部收敛到这里。
- **`agents/` 下每个文件 30~80 行**：只是 graph 装配 + 默认 prompt。
  如果超过 200 行，说明逻辑漏到 agent 层了，应该下沉到 nodes 或 orchestration。

---

## 6. 第一步（M0）做什么

只验证抽象，不追求功能：

1. 实现 `Run` / `Step` / `Event` / `MemoryStore` / `ContextWindow` 这几个数据类。
2. 实现 `LLMNode` —— **唯一一份**流式装配。
3. 实现 `ToolNode` + `ToolExecutor` + 一个最简的 `PolicySet`（只 allow）。
4. 实现 `Graph` + `RouterNode`，能跑通 ReAct。
5. 用 v2 重写一个 ReAct。行数应该比 v1 的 `run` + `run_stream` 加起来少 40% 以上
   —— 如果做不到，说明抽象选错了。

M0 不做：上下文压缩、artifact 外置、断点恢复、policy DSL、新 TUI。

### 验收标准

- v2 ReAct 能通过 v1 现有的 austere_react 测试（行为兼容）。
- 流式和非流式由同一份编排代码服务。
- 加一个 RouterNode 改成"连续 3 次工具失败就走 fallback"，改动只在 graph
  装配的地方，不动任何 node 内部。

如果做到一半发现"为了通过测试又复制了一份代码" —— 抽象选错了，回到本文重新切。

---

## 7. 后面几步

| 阶段 | 内容 |
|---|---|
| M0 | runtime + LLMNode / ToolNode + ReAct 跑通 |
| M1 | PlanSolve / Reflection 改写成 Graph（验证组合性） |
| M2 | PolicySet + 结构化 ToolResult + ArtifactStore |
| M3 | ContextBuilder 几种策略（FullHistory / Recent / Summarizing） |
| M4 | typed Event 接到 TUI，弃用旧 `on_event` |
| M5 | Run 可持久化、可断点恢复 |
| M6 | sub-agent / 把 agent 当工具用（SubGraphNode） |

每个阶段都应该**在当前仓库里就能 ship 并被 REPL 用上**。
要不要拆独立仓库，是 M3 之后再说的事 —— 那时 public API 才稳定。

---

## 8. v2 不做的事

- 不重写 LLM 层。`BaseLLM` / `OpenAICompatibleLLM` 已经够干净。
- 不上向量数据库、不做长程记忆。先把 short-term context 切干净。
- 不替换 MCP。MCP 还是首选的工具来源，只是**信任边界由 runtime 决定**。
- 不做多 agent 调度框架。SubGraph 够用，更复杂的先用代码组合。
- 不为 v1 做兼容层。v1 austere 留作 learning baseline，不往上叠新能力。

---

## 9. 还没想清楚的几个问题

这几个问题写 M0 时会自己被逼出答案，本文先不答：

1. node 之间传 `RunState` 还是 `NodeResult` 列表？（影响 graph 的可调试粒度）
2. `ContextBuilder` 绑定到 node 还是绑定到 graph？（影响多 phase 不同策略怎么写）
3. `REQUIRE_APPROVAL` 是让 graph 暂停，还是 inline 异步等待？（影响断点恢复怎么做）
4. `Event` 走 `asyncio.Queue` / `AsyncIterator` / 回调，挑哪个？（影响多消费者和背压）
5. `ToolResult.artifacts` 存内存、写文件、还是写对象存储？（M2 时再决定）

**先写 M0 的原型代码，再回头答这五个问题。** 在白板上想，很容易自己说服自己。

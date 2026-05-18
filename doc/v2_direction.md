# V2 Design Direction

本文记录当前项目从学习型 agent framework 继续演进到更正规 runtime 的大致方向。

当前仓库已经完成了学习目标：能清楚展示 tool calling loop、流式输出、MCP 工具接入、REPL/TUI、Plan-Solve、Reflection 等基本模式。但如果继续叠加更复杂的 agent 编排，需要避免在现有 austere 架构上硬扩展。

建议方向是：保留现有 `core/agent/austere_*` 作为 v1/learning baseline，在当前仓库中开启 v2 原型。可以先使用 `core_v2/` 或 `core/runtime/` 做设计验证。等 v2 的核心抽象稳定后，再决定是否迁移到新仓库。

## Current Constraints

### Austere agent 边界过窄

当前 `AustereReAct`、`AusterePlanSolve`、`AustereReflection` 的价值在于极简和可读，但它们更像固定模式 agent，而不是通用编排 runtime。

主要限制：

- phase 固化在 agent 类内部，不容易组合。
- loop、tool policy、memory、event callback 耦合在具体 agent 实现里。
- agent 间通信没有统一协议。
- 缺少任务、步骤、状态机、子 agent、恢复执行等概念。

v2 不应继续从更复杂的 `Agent` 类开始，而应从 runtime 和 node/graph 抽象开始。

### Context 和 Memory 混在一起

当前 `MemoryBuffer` 同时承担 conversation history、token budget、pruning、system prompt 管理、usage 更新等职责。

这在学习阶段足够直观，但正规化后会限制：

- 不同 phase 使用不同 context policy。
- tool result 压缩或外置。
- sliding window、summary memory、retrieval memory 并存。
- 不同模型使用不同上下文构造策略。
- 区分“长期保存的记忆”和“本次 LLM call 实际看到的上下文”。

v2 应明确：Memory 是存储，Context 是一次模型调用前的投影。

### Tools 和 MCP 权限模型偏 toy

当前工具系统已经有 sandbox、approval、host workspace 限制等机制，但权限控制仍偏分散：

- `requires_approval=True` 粒度太粗。
- 工具内部 guardrail 和 runtime policy 没有清晰分层。
- MCP server 是能力来源，但不应该天然可信。
- 缺少统一的 invocation audit、risk level、scope、filesystem/network policy。

v2 应把权限、安全、审计作为 runtime 的一等能力，而不是散落在各个 tool 实现里。

## Proposed V2 Shape

### Runtime-first abstraction

建议从以下概念切入，而不是直接设计大而全的 Agent 基类：

```text
Run
  Context
  State
  Messages
  Tools
  Policy
  Events

Node
  LLMNode
  ToolNode
  RouterNode
  HumanApprovalNode
  SubAgentNode
```

Agent 可以是 graph/runtime 的一种封装，而不是最底层抽象。

### Context system

建议拆出以下职责：

```text
MemoryStore
  保存消息、工具结果、artifact、summary、run history

ContextBuilder
  每次 LLM call 前选择哪些内容进入上下文

ContextWindow
  模型实际看到的 messages、token budget、截断/压缩报告

RunState
  当前任务执行状态，不等于模型上下文

ArtifactStore
  文件、代码块、大工具输出等外置结果
```

核心原则：

- Memory 不直接等于 messages。
- ContextBuilder 是可替换策略。
- 大型 tool result 默认不直接塞回上下文，应先变成 artifact 或 compressed observation。
- 每个 phase/node 可以有自己的 context policy。

### Tool and MCP policy layer

建议把工具执行拆成：

```text
ToolDefinition
  name, schema, description, risk level

ToolProvider
  local registry, MCP server, remote tool source

ToolPolicy
  allow, deny, approval, sandbox, network, filesystem scope

ToolInvocation
  tool name, args, caller, phase, run id

ToolExecutor
  policy check, execution, result normalization, audit logging

ToolResult
  status, stdout, stderr, data, error, exit code, metadata
```

权限配置不应只靠 `requires_approval`，而应能表达更细的策略，例如：

```yaml
tools:
  run_bash:
    approval: always
    cwd: workspace
    network: false
    write_paths:
      - ./tmp
      - ./outputs
    deny_commands:
      - sudo
      - curl | sh
```

MCP server 只负责提供能力。是否允许调用、是否需要审批、能访问哪些路径、是否允许网络，应由 runtime 统一判断。

## Suggested Migration Path

1. 冻结现有 austere agents 的定位：继续作为 learning baseline 和行为参考，不再向里面塞复杂编排能力。
2. 在当前仓库创建 v2 原型目录，例如 `core_v2/` 或 `core/runtime/`。
3. 先实现最小 kernel：`RunContext`、`ContextBuilder`、`ToolPolicy`、`ToolInvocation`、`LLMNode`。
4. 用 v2 kernel 重写一个最小 ReAct，不追求功能多，只验证抽象是否干净。
5. 将 Plan-Solve 和 Reflection 迁移为 node/graph 组合，验证复杂编排是否自然。
6. 补齐工具权限、上下文压缩、artifact 外置、audit log。
7. 当 v2 抽象稳定后，再决定是否独立成新仓库。

## When To Create A New Repository

暂时不建议立刻新建仓库。更好的方式是在当前仓库中原型验证 v2。

可以在以下条件出现时再拆新项目：

- v2 public API 已经清晰，且不希望兼容 v1 学习代码。
- README、包结构、测试分层已经明显从 learning project 转向 runtime/project。
- `demo/`、playground、austere agents 对新定位造成负担。
- 计划发布为独立包或长期维护的工具。
- 新项目需要更干净的历史、命名和用户入口。

## Near-term Design Questions

- v2 是更像 LangGraph 风格的 node graph，还是更轻量的 custom runtime？
- `RunState` 的最小结构是什么？
- ContextBuilder 的输入输出协议如何定义？
- tool result 默认是 message、artifact，还是二者都有？
- MCP provider 的 trust boundary 放在哪里？
- policy 配置是 Python API 优先，还是 YAML/TOML 配置优先？
- 事件系统是否继续沿用 `on_event(phase, event_type, detail)`，还是改为 typed event？

这些问题不需要一次性定稿。v2 的第一步应该是写一个足够小的 runtime spike，用实际代码检验抽象。

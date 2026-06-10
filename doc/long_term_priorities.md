# Austere 长期演进优先级

本文记录 Austere 作为长期项目时，适合尽早推进的 Top 5 方向。排序依据不是功能是否显眼，而是它们是否会影响测试基建、持久化格式、节点接口、公共 API 和恢复语义。越晚做这些基础设施，后续迁移成本越高。

## 1. LLM Mock / 录制回放

这是最高优先级的质量基础设施。

Austere 的核心行为依赖 LLM streaming、tool call、reasoning 字段、JSON mode 和 planner 输出。这些外部行为不稳定，真实 API 又有成本和密钥门槛。当前测试覆盖已经较完整，但真实 provider 行为很难低成本回归。

建议在 `BaseLLM` / `OpenAICompatibleLLM` 边界增加 record/replay wrapper：

- 录制非流式 `LLMCallResult` 和流式 `StreamChunk` 序列。
- 回放时不访问真实 API，保持和运行时同样的 node/tool/context 路径。
- 支持按 provider、model、请求摘要和 fixture 名称索引。
- fixture 不应记录 API key、环境变量值或其他敏感内容。

收益：

- CI 可以跑接近集成测试的真实行为回归，零 API 成本。
- 新 contributor 不需要配置 API key 就能跑核心回归。
- 后续重构 planner、context、provider adapter、tool call 解析时有真实样本兜底。

## 2. Provider Capability + ModelRouter

当前多个 node 在构造时直接接收同一个 `BaseLLM` 实例，例如 `LLMNode`、`LLMStructNode`、`SummarizeNode` 和 `PlanDraftNode`。这个单模型假设会继续扩散。未来如果要让 compact 使用便宜模型、planner 使用 JSON-mode 强的模型、主 ReAct 使用高能力模型，就需要大面积修改 node 和 graph builder。

建议尽早引入 `ModelRouter`，同时让 LLM 暴露能力信息：

```python
class ModelRouter(Protocol):
    async def acquire(self, node_id: str, purpose: str) -> BaseLLM: ...
```

能力模型可以先覆盖：

- tool calling
- JSON mode
- reasoning / thinking 字段
- vision / image input
- stream usage
- context window

初始实现可以是 `SingleModelRouter`，始终返回同一个 LLM，行为不变。关键是先把 node 和 graph builder 的长期接口定下来，避免 provider 特判散落到各处。

## 3. 增量 Snapshot / SQLite Run Store

状态：已落地。当前默认后端为 `SQLiteRunStore`，`FileRunStore` 保留为显式选择的 JSON snapshot 后端。

持久化格式是最难晚改的部分之一。

此前 `FileRunStore` 每次 checkpoint 都写完整 JSON snapshot，并通过轻量 `SavedRunRecord` 扫描支持 `/runs`、workspace-aware latest resume 和坏快照 reporting。短期简单可靠，但长期会遇到几个问题：

- autosave 每步写完整 run，随着 step、event、artifact 增长会浪费 IO。
- `~/.austere` 下的历史 run 越多，schema migration 越难。
- `/runs`、replay、按状态查询、按时间查询都更适合索引存储。
- 多模态、大 artifact、tool journal 会进一步放大 snapshot 体积。

已新增 `SQLiteRunStore`，不删除 `FileRunStore`：

- run 元数据、state、step、event、memory item 分表存储。
- step/event 采用 append-only 写入。
- JSON snapshot 仍可通过 `--run-store file` 显式使用，但不会自动迁移到 SQLite。
- `/runs` 和无参数 `/resume` 的 saved-run 选择优先走 SQLite 索引查询。

这项应该早做，因为它会影响 resume、autosave、replay、tool journal 和 artifact store 的长期形状。

## 4. SDK 简化 API + Public API 边界

状态：已落地第一版。公共 SDK 边界位于 `austere/api/`，顶层 `austere` 包 re-export `ask`、`Client`、结构化 result types 和 SDK 错误类型。

Headless 能力已经存在，但外部嵌入不应被迫理解 `AgentRuntimeV2`、runner、frontend、policy、workspace、provider config 等内部概念。当前薄封装提供稳定入口：

```python
import austere

result = await austere.ask("帮我分析这个项目", workspace="./my-project")
```

第一版保持克制：

- 默认使用 `NullFrontend`。
- 暴露常用 provider、model、workspace、tool mode、approval policy 参数。
- 返回结构化结果：answer、run_id、status、messages、tool_calls、artifacts、usage。
- 对 SDK 用户提供清晰错误信息，而不是直接泄漏 CLI/TUI 语义。
- 多轮场景可复用 `austere.Client`，底层由 `austere.app.factory.build_headless_runtime()` 统一装配 headless runtime。

这个方向已经倒逼 public API 边界变清楚，也为 CI/CD script、其他工具集成和未来 Web/daemon 模式打基础。后续仍可继续扩展 resume/load existing run、streaming event callback、计划模式 SDK review callback 等更高阶入口。

## 5. Tool Invocation Journal

状态：已落地第一版。SQLite 后端将 journal 写入 `runs.sqlite3` 的 tool invocation 表，File 后端写入每个 run 目录下的 `tool_invocations.jsonl` sidecar。

工具执行可靠性是长期 agent 的核心能力，尤其是 `WRITES_FS`、`RUNS_CODE`、`NETWORK` 和 `DANGEROUS` 工具。

当前 resume 粒度仍是 node boundary；tool invocation journal 补上了 tool call 内部状态，让系统能区分未开始、已经开始但结果未知、以及已经完成但结果未持久化。长期看，这会影响恢复、安全审计和用户信任。

已引入 invocation journal，记录工具调用生命周期：

- planned
- policy_decided
- approval_required / approved / denied
- started
- completed / failed
- unknown_after_crash

journal 已与 `ToolExecutor`、`ToolNode`、persistence 和 TUI 事件联动。对高风险工具，恢复时能明确提示用户“这个调用可能已经执行过”，而不是盲目重试。

后续重点不再是是否有 journal，而是继续强化 once-only / at-least-once / unknown-state 的用户确认、重放视图、外部副作用审计和可能的手动 resolve 流程。

## 暂不进入 Top 5 的方向

以下方向仍然有价值，但不属于最需要抢占架构窗口期的前五项：

- 更多 first-party tools，例如 `diff`、`git_log`、`json_path`：成本低、用户感知强，可以穿插做，但晚点做迁移成本不高。
- 多模态输入：很重要，但最好建立在 capability model、message content abstraction 和 artifact store 之上。
- 通用 subgraph entrypoint：planner 已证明子图模式有效，但当前硬编码入口还能支撑一段时间；等基础接口稳定后抽象更稳。
- 更强 sandbox：安全价值高，但建议先把 tool journal、capability 和持久化语义打牢，再扩大隔离层。

## 建议执行顺序

```text
LLM 录制回放
  -> Provider Capability + ModelRouter
  -> SQLite 增量 RunStore
  -> SDK 简化 API
  -> Tool Invocation Journal（已落地第一版）
```

这条路径先补测试和接口地基，再处理持久化和外部 API，最后强化工具执行恢复语义。后续多模态、更多 provider、Web/daemon、通用 subgraph 和更强 sandbox 都会更容易落地。

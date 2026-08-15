# Stage 0 实验记录 —— remote-bash 多分支经验压缩

> 创建 2026-06-24 · 最后修改 2026-06-24

日期:2026-06-24

本文记录 `doc/notes/proposed/2026-06-23-future_direction.md` 中 Stage 0 的一次离线验证。实验目标不是实现编排,而是验证一个核心假设:

> 多个子 agent 从同一个 git node 出发后,它们的真实 git 结果能否被压缩成 master / 人可以据以行动的经验报告?

## 实验对象

- 外部项目:`/Users/wybiacx/Project/test_my_agent/remote-bash`
- 项目类型:Rust / Axum / MCP-over-SSE remote bash server
- 原始 base:`6343afc66bc648b94129b6d54d76515b60d84abe`
- 任务域:可逆文件改动,以测试补全和小 bug 修复为主
- 不碰范围:不实现 sandbox,不做完整 HTTP/SSE 集成测试,不执行危险命令

选择该项目的原因:

- 体量小,适合 2~3 个子 agent 在一轮内完成真实改动。
- 模块边界清楚:`handler.rs` / `executor.rs` / `protocol.rs` / `session.rs` / `tls.rs`。
- 有明确可测面:协议、认证、session、TLS fingerprint、MCP content formatting。
- 存在真实但小的 bug 空间,能检验失败/发现是否有信息量。

## 分支设计

手动创建三个 worktree,分别派发不同意图:

| 分支 | commit | 意图 |
| --- | --- | --- |
| `stage0/local-unit-tests` | `f2dc2f1` | 覆盖纯逻辑模块,优先 `session` / `protocol` / `executor::to_mcp_content` |
| `stage0/handler-protocol-tests` | `fa48ae4` | 覆盖 `handler.rs` 的 JSON-RPC / MCP 协议行为 |
| `stage0/security-edge-tests` | `b85caab` | 覆盖 Bearer token、错误路径、`parse_id_from_body`、TLS fingerprint 纯逻辑 |

三个分支完成后分别 commit,再收集 evidence:

- agent 最终报告
- `git diff --stat`
- `git diff`
- `cargo test`
- `cargo fmt --check`
- `cargo clippy -- -D warnings`

随后在原始项目根目录启动一个独立蒸馏 agent,只读 `.stage0-evidence/` 和源码上下文,输出 Stage 0 决策报告。最后再派一个干净心智的整合 agent,从原始 base 新建 `stage0/integrated-tests`,手工整合精选结果。

## 分支结果

### A:local-unit-tests

验证结果:

- `cargo test`:30 passed
- `cargo fmt --check`:通过
- `cargo clippy -- -D warnings`:通过

主要贡献:

- 发现并修复 `executor::to_mcp_content` 的 timeout 文案 bug。
- 增加 `to_mcp_content` 的 stdout / stderr / timeout / exit code / empty result 组合测试。
- 增加 `session.rs` 生命周期测试,覆盖 create / send / remove / dropped receiver / multiple sessions。
- 增加 `protocol.rs` 正向 serde 与序列化测试。

关键信号:

- `format!("[timed out after {}s]", r.stderr)` 把完整 stderr 字符串当作秒数使用,会生成错误输出。这个 bug 有源码和测试双重证据。
- agent 自述“33 个测试”,但实际 `cargo test` 是 30 个。说明最终判断必须以机器证据为准,不能信任 agent 自述数字。

### B:handler-protocol-tests

验证结果:

- `cargo test`:16 passed
- `cargo fmt --check`:通过
- `cargo clippy -- -D warnings`:通过

主要贡献:

- 覆盖 `initialize`、`tools/list`、unknown method、`tools/call` 参数错误、notification / ping。
- 添加 `HandlerError #[derive(Debug)]`,使测试可以直接 unwrap 错误结果。
- 用一个安全的 `echo hello` 测试穿过 `handle_method -> handle_tools_call -> execute_bash -> to_mcp_content` 链路。

关键信号:

- handler 协议层值得单独覆盖,A 分支的纯逻辑测试不够。
- notification “端到端不发送响应”仍未自动化验证,当前只是通过代码审查确认 `message_handler` 中的 `if let Some(ref id)` 守卫。
- B 也发现了 timeout 文案 bug,但没有修复。失败/未处理分支仍然提供了有价值障碍地图。

### C:security-edge-tests

验证结果:

- `cargo test`:41 passed
- `cargo fmt --check`:通过
- `cargo clippy -- -D warnings`:通过

主要贡献:

- 覆盖 `extract_bearer_token`、`verify_token`、`parse_id_from_body` 的边界行为。
- 覆盖 `protocol.rs` 的反序列化失败路径。
- 提取 `tls::fingerprint_sha256` 纯逻辑函数,消除两处 SHA-256 fingerprint 重复实现,并增加测试。

关键信号:

- `JsonRpcRequest::id` 的 `null` 语义存在不一致:serde 反序列化为 `None`,但 `parse_id_from_body` 会得到 `Some(Value::Null)`。本轮只记录,不改行为。
- C 与 A 在 `session` / `protocol` 上有明显重复,直接 merge 会引入冗余。

## 蒸馏结论

蒸馏报告给出了可行动判断:

- 不直接 merge 三个探索分支。
- 剪掉重复测试和格式化变体。
- 继承 A 的 executor bugfix 和 executor/session/protocol 高价值测试。
- 继承 B 的 handler 协议测试和 `HandlerError` testability 改动。
- 继承 C 的 token / `parse_id_from_body` / TLS fingerprint 覆盖。
- 保留 `id:null` 语义不一致作为已知设计点,暂不修改协议行为。

这满足 Stage 0 的核心验证标准:报告足以让 master / 人剪枝、选择下一步,并能生成下一轮新 agent prompt。

## 精选整合结果

整合分支:`stage0/integrated-tests`

最终验证:

| 命令 | 结果 |
| --- | --- |
| `cargo test` | 72 passed, 0 failed |
| `cargo fmt --check` | exit 0 |
| `cargo clippy -- -D warnings` | exit 0 |

整合内容:

- `executor.rs`:继承 timeout bugfix 与 9 个 `to_mcp_content` 组合测试。
- `handler.rs`:继承 B 的 16 个协议测试 + C 的 18 个 token / id parsing 测试。
- `protocol.rs`:整合 A 的正向 serde / 序列化测试和 C 的失败路径测试,共 15 个。
- `session.rs`:以 A 的 10 个生命周期测试为主体,C 的重复项不继承。
- `tls.rs`:继承 `fingerprint_sha256` 提取和 4 个纯逻辑测试。

整合 agent 的行为符合 Stage 0 期望:它没有机械 merge,而是在蒸馏报告约束下做了去重和取舍。

## 未覆盖边界

本轮明确留下以下边界:

- `execute_bash` 真实进程执行。
- `message_handler` 完整 HTTP/SSE 流程。
- `push_error` 中 `tokio::spawn` 的异步推送行为。
- `compute_fingerprint_from_file` 的真实 PEM I/O 路径。
- notification 端到端不发送响应。
- `tools/call` 非零退出码和 timeout 的全链路行为。
- `JsonRpcRequest::id null` 与 `parse_id_from_body` 的语义不一致。

这些不属于 Stage 0 失败,而是后续验收 gate 或 Stage 1 可选择的任务材料。

## 对 Stage 0 假设的判定

结论:通过。

理由:

- 经验压缩没有停留在 summary,而是产出了可执行决策:继承什么、丢弃什么、下一轮怎么派。
- 失败或不足信息有价值:B 未修复 bug、C 发现但未改 `id:null` 语义,A 自述测试数错误,都帮助 master 校准信任。
- 真实 git node 提供了比 agent 自述更可靠的证据面:diff、测试输出、lint 输出可以交叉验证。
- “干净心智 + 提纯先验”在整合分支上有效:新 agent 没有续用旧分支,而是从 base 出发整合到 72 个通过测试。

## 方法论收获

- Stage 0 可以不写任何编排代码,只靠手动 worktree + evidence + 蒸馏 prompt 验证核心命门。
- evidence 必须包含机器输出。agent final answer 只能作为辅助材料,不能作为事实来源。
- 蒸馏报告最有价值的不是“选赢家”,而是剪掉重复和坏方向。
- 近似成功分支不应直接当 base。即使三个分支都通过测试,直接 merge 仍会带来重复测试和冲突;正确动作是新建整合分支。
- 下一个阶段应优先验证 N=1 的派发-验收-再委派闭环,而不是立刻做 fan-out 编排。

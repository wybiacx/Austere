# Austere v0.5.0 更新日志

发布日期：2026-07-06

本次发布包含自 `v0.4.0` 以来的变更，并将发布元数据更新为 `v0.5.0`。

## 重点更新

- 新增 `fs_auto_safety` 审批档位：达到审批门槛的执行工具命令会先经过 LLM 安全审查——`safe` 一次性自动放行，`uncertain`/`dangerous` 落回人工审批，审查失败或超时始终降级为人工审批。
- 通过 SAFE 的 `enter_plan_mode` 工具支持 Agent 自主进入 plan 模式，不再只能靠 `/plan` 或 `@planner` 进入。
- 启用 Anthropic prompt caching，注入 block 级 `cache_control` 断点，并新增 prompt cache 统计。
- 检测到 `PATH` 上有 `rg` 时用 ripgrep 支撑文本搜索，否则回退到纯 Python `grep`。
- SDK 可通过 `tool_selection` / `FilteredToolProvider` 限制 Agent 的工具面，headless 调用方可据此屏蔽交互式工具。
- 重做 TUI 显示与交互，包括带延迟调用块渲染的 transient 审批流。

## 审批与安全

- 在 `manual`、`fs_auto`、`auto` 之外新增 `fs_auto_safety` 审批模式。该模式下，达到 `REQUIRE_APPROVAL` 的命令会先由 `CommandSafetyReviewer` 审查再做审批决策。
- `safe` 判定一次性自动放行该命令（记为 `llm_safety_review:safe`，绝不写入 bash 前缀存储）。
- `uncertain` / `dangerous` 判定落回人工审批，并把判定结果 transient 地附在本次调用上。
- 审查失败或超时降级为人工审批，绝不自动放行。
- 审查模型通过 setting.json 的 `safety_review` 配置；缺失审查 key 时降级为不可用，绝不阻塞启动。

## Plan 模式

- 新增 SAFE 的 `enter_plan_mode(task)` 工具。plannable 工具路由会把记录的请求转成 `plan_enter` 转移。
- 工具返回的每个结果都设置 `stop_batch=True`，因此同批次的尾随工具调用绝不会在计划审阅前执行；该承诺在拒绝、报错和崩溃恢复各路径下都成立。
- 滥用控制：每个用户回合最多一次自动进入，外加 `--no-auto-plan` CLI 关闭开关。该工具仅在设置了 plan-state provider 时注册，headless 组装默认不注册。

## LLM 与 Provider

- 默认在 system 尾部和最后一个可缓存 message block 注入 block 级 `cache_control`（`{"type": "ephemeral"}`）断点，启用 Anthropic prompt caching。`params` 的 `cache_control` 是仅作用于 adapter 的开关（`false` 关闭，dict 覆盖标记，如 `ttl: "1h"`）。
- Anthropic 的 prompt/total 用量统计计入 cached tokens。
- 新增 prompt cache 统计追踪。
- Responses 输出项作为 input 重放时清理仅属于 response 的字段，并保留 Responses 的 tool-loop payload。
- 修复 event-backed replay 中 assistant 文本的恢复。
- 支持可配置的 LLM user agent。

## 工具

- 文本搜索工具在可用时改用 ripgrep（尊重 `.gitignore`，支持 ripgrep 原生参数），否则用纯 Python `grep`；TUI 将两者统一显示为 `search` 标签。
- 重写纯 Python `grep`：基于整 buffer 搜索并带 bytes 快速路径，默认排除噪声目录（`.git`、`node_modules`、`.venv`、`__pycache__`、缓存；`no_default_exclude=true` 可关闭），跳过二进制/超大文件，并按文件统计跳过情况。
- 把 filesystem toolset 拆分为聚焦模块（`state`、`paths`、`reads`、`search`、`replace`、`mutations`、`writes`、`common`），统一由 `toolset.py` facade 暴露。
- 新增 `MANAGES_PROCESS` 风险等级并强制后台任务归属：`bash_output` / `bash_kill` 拒绝其他 run 拥有的任务。`MANAGES_PROCESS` 被排除在 planner 模式之外，并在 rollback 审计中计为未知副作用。
- 限制 `git_diff` / `git_show` 输出，带 numstat 降级和前台持久化。
- 修复 shell red line 不再误拦作为子命令的 `format`，并阻止 shell env 展开导致的风险降级。
- host 模式现在把完整用户环境继承进 bash/shell 子进程（env 过滤不是安全边界，逐条审批才是）。
- 优化平台特定的 shell 执行指引与 schema（PowerShell `&&`/`||` 检测、`mkdir` 行为、timeout 说明）。

## SDK

- 新增 `tool_selection`（`ToolSelection`：name allow/deny + risk-set allow/deny，deny 优先）。设置后，组装好的 provider 会被包进 `FilteredToolProvider`，在 listing 层过滤，被移除的工具不会到达 LLM。通过 `ask` / `Client` / `HeadlessRuntimeConfig` 暴露。
- headless 调用方据此屏蔽 `ask_user_question` 等交互式工具——其 `USER_INPUT` 风险绝不自动放行。

## TUI 与交互体验

- 重做 TUI 显示与交互。
- 新增带延迟调用块渲染的 transient 审批流。
- 把 rg/grep 显示标签统一为 `search`。
- 单个只读调用与批量共用同一紧凑行渲染。
- 把安全审查进度移入 live region 并重排 verdict 行样式。
- 把子提示回显渲染为 user message，而不是标尺线。
- 规范化只读 path 摘要，包括被分隔符拆开的 path。
- 把 compact 渲染器的 Markdown 列表符号换成 dash。

## Runtime

- ReAct 现在在 final 回复为空时重试，而不是以空白响应暂停。

## 清理

- 移除未使用的 `--trust` 标志及其整条链路。`--trust` 从来不是安全边界；真正的防线是逐条审批，不可信任务用 `--tool-mode sandbox`。
- 移除未使用的 LLM record/replay 基础设施。

## 文档

- 重做 README：居中头部、SVG 终端演示、分层章节。
- 补充 SDK `tool_selection` / `FilteredToolProvider` 文档。
- 更新 filesystem toolset 文档。
- 去重并收紧 system prompt，新增纪律规则，重新平衡 prompt catalog。

## 兼容性说明

- 仍然要求 Python 3.12。
- 发布产物仍为 Cython platform wheel，不是 pure Python wheel。
- `--trust` 标志已移除。请使用逐条审批，不可信任务用 `--tool-mode sandbox`。
- 随 record/replay 基础设施一并移除了 `--llm-record` / `--llm-replay` 支持。
- run snapshot schema 仍为 `v5`；v0.4.0 保存的 run 无需迁移即可加载。
- Windows 仍不支持 shell sandbox。
- Rollback 仍然只能精确回滚 first-party filesystem `write_file` 和 `update_file` 记录到的 workspace mutation。

## 推荐发布前验证

打 tag 和发布前建议执行：

```bash
uv run pytest
uv run ruff check .
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```

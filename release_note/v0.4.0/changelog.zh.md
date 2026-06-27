# Austere v0.4.0 更新日志

发布日期：2026-06-27

本次发布包含自 `v0.3.0` 以来的变更，并将发布元数据更新为 `v0.4.0`。

## 重点更新

- 新增任务管理工具：`task_create`、`task_list`、`task_get`、`task_update`。
- TUI 在任务工具启用时新增固定显示的实时任务面板。
- 新增 skill 子系统，内置 `skill-creator` 和 `skill-installer` 指令手册，并支持
  `/skill` 命令。
- 新增 Markdown web fetch，并为工具输出和 memory 增加持久化 `austere://` 资源处理。
- 通过 `~/.austere/setting.json` 统一 LLM 配置，包括 provider alias、model alias、
  原始请求参数、模型能力、token budget 和 compact 阈值。
- 新增基于 Markdown 文件的 `austere://memory`，并把 global / project memory 的使用规则注入运行时指令。
- 引入平台无关的 `AgentSession` 协议，以及 app 层事件、交互、view-model 边界，便于未来 GUI、WebUI、SDK 和 headless 集成。
- 改进 planner handoff、用户问题处理和计划审阅流程。
- 重做 TUI streaming、live display、中断处理和工具输出渲染。

## 配置

- reasoning、thinking、输出 token 和 runtime 调优不再使用参数类环境变量。
- API key 和 provider base URL 仍然通过环境变量配置：
  `DEEPSEEK_API_KEY`、`OPENROUTER_API_KEY`、`ANTHROPIC_API_KEY`、
  `OPENAI_API_KEY`，以及对应的 `*_BASE_URL`。
- LLM 生成参数现在应写入 `~/.austere/setting.json`。
- DeepSeek 和 OpenRouter preset 可在 `setting.json` 中通过
  `preset: "deepseek"` 和 `preset: "openrouter"` 复用。
- 使用内置 OpenRouter preset 时，默认会注入按 run 稳定的 `session_id`。
- SDK 默认读取 `~/.austere/setting.json`，也提供显式选项用于关闭或重定向配置读取。

## Runtime 与工具

- Runtime instructions 会随 run 捕获并在 `/resume` 和 `austere --resume` 时恢复，避免
  system prompt 前缀漂移影响 prompt cache 和可复现性。
- First-party 工具说明迁移到各工具实现自己的 instruction source，只在对应工具注册时注入。
- calculator、date utilities 等 helper builtins 仍保留实现，但不再进入默认 first-party 工具集。
- MCP 新增 SSE transport 支持。
- 移除 bundled MCP stdio adapters；外部 MCP 仍然只在显式提供 config 时加载。
- Git revision 输入会更严格地拒绝类似 option 的参数。
- Windows shell 命令拼接和 git 输出 UTF-8 解码更稳健。
- Skill resource path 现在会规范化，skill 读取失败时会提示 reload。

## 持久化、资源与回滚

- 新增 stored tool outputs 的持久化 resource URI 支持。
- 新增截断执行输出的持久化能力。
- Rollback 在回滚后会裁剪未来工具输出，并在 approval 流程中更清晰地映射展示路径。
- 内部把部分 memory 概念重命名为 history；用户可见的 Markdown memory 仍通过
  `austere://memory` 使用。
- Graph metadata、history metadata 和 tool metadata 类型更明确。

## TUI 与交互体验

- 用 persistent input session 替换旧 TUI live display 路径。
- 降低 streaming redraw 压力。
- 新增可见的 LLM retry 和 stream interruption 状态。
- 工具输出现在会流式显示在 TUI 中。
- tool-output tail 会在 delta 到达时重绘。
- 围绕 planner、用户问题和 filesystem preview 优化 approval 与 prompt 行为。

## SDK 与前端集成

- 新增平台无关的 Agent Session Protocol。
- 新增 app 层 event、interaction 和 view-model 边界，使 terminal、headless、SDK、GUI 和 WebUI 集成不需要依赖 TUI 内部实现。
- 补充 frontend integration boundaries 和 eval design notes 文档。
- SDK settings loading 现在跟随 headless 路径。

## 文档

- 同步 architecture 和 agent reference 文档，使其匹配当前 package layout。
- 新增 `setting.json` 文档和示例配置。
- 补充 skill subsystem 行为文档。
- 补充 austere resource architecture 文档。
- 新增 fork-explore agent workflow 的 future direction notes。
- 新增 eval design notes。
- 精简 always-injected repository constraints。

## 修复

- 修复带引号 attach path 的处理。
- 修复隐藏 web fetch subtree，以及截断 web fetch 内容的持久化。
- 修复 Anthropic thinking 配置：thinking 开启时过滤不兼容的 temperature 参数。
- 修复 project memory scope 稳定性。
- 修复 planner-disabled read tools 在 planner context 中的隐藏行为。
- 修复删除 obsolete tasks 前的 task-list verification 指引。
- 修复 Windows 下 shell tool name、symlink 和 console tests 的兼容性问题。

## 兼容性说明

- 仍然要求 Python 3.12。
- 发布产物仍为 Cython platform wheel，不是 pure Python wheel。
- `--trust` 仍只是便利开关，不是安全边界。
- Windows 仍不支持 shell sandbox。
- Rollback 仍然只能精确回滚 first-party filesystem `write_file` 和 `update_file`
  记录到的 workspace mutation。
- run snapshot schema 升级到 `v5` 且不再向后兼容：`v4` saved run 无法再加载，
  会在 `/runs` 中标记为 `corrupted`。捕获的 runtime instructions 改为内容寻址存储，
  并在多个 checkpoint 间去重。

## 推荐发布前验证

打 tag 和发布前建议执行：

```bash
uv run pytest
uv run ruff check .
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```

# Austere v0.6.0 更新日志

发布日期：2026-07-19

本次发布包含自 `v0.5.0` 以来的变更，并将发布元数据更新为 `v0.6.0`。

## 重点更新

- 用 workspace-writable 的 OS 沙箱（macOS 用 `sandbox-exec` 的 Seatbelt，Linux 用 bubblewrap）替换原先的 unshare 沙箱，并将 **sandbox 设为默认工具模式**：不带 `--tool-mode` 时 CLI 优先用 sandbox，无可用后端时（Windows 等无后端主机）带一行提示降级为 host。
- 沙箱审批做成能力优先：沙箱感知的安全审查、越界文件系统访问门控、沙箱内 git 元数据只读、可配置的额外可写根，以及由模型驱动的 per-call `sandbox=false` 逃逸。
- 围绕 per-session 命名 plan 文件重做 plan 模式：`write_plan` / `update_plan` 起草文件，无参 `exit_plan_mode` 提交，退出审批面板即计划审阅。
- 新增 system-reminder 注入机制，内置 tasks、interrupts、compaction、crash-recovery 的 provider。
- 新增 Ctrl+V（及 Windows Terminal 安全的 Alt+V）粘贴剪贴板图片作为提示附件，含通过 interop 从 WSL 读取 Windows 剪贴板。
- 内置 `code-review` skill，并把 TUI 渲染重做为统一的 ⏺/⎿ 块体系。

## 沙箱

- 用 OS 沙箱替换基于 unshare 的沙箱：保持 workspace 根加 per-call runtime 目录、`/tmp`、`/var/tmp` 可写，其余文件系统可读但不可写（macOS 还开放工具链硬编码的 per-user Darwin 临时/缓存目录）。
- CLI 默认改为隐式 sandbox：启动时有可用后端则优先 `sandbox`，否则带一行提示降级为 `host`。在无后端主机上**显式** `--tool-mode sandbox` 保持 fail-closed（直接报错而非降级）。SDK/headless 默认不变（`host`）。
- 沙箱感知审批：真正被沙箱限制的 first-party bash/shell 命令用收窄的安全画像审查（本地编辑/测试/构建、锁定依赖重装为 `safe`；新装包、git 状态变更、越界/`/tmp` 删除、界内大规模破坏、外发数据仍为 `uncertain`/`dangerous`）；其余走更严格的 host 画像。
- 让沙箱内可写 workspace 根下的 git 元数据只读，因此 `git init` / `git clone` 到 workspace、以及对已发现 `.git` 路径的写入在沙箱内会失败；`.git` 为 symlink 的 workspace 在无法按路径模式保护的后端上 fail-closed。
- 通过 setting.json 的 `sandbox.writable` 和 `--sandbox-writable` 支持配置额外可写根，在 configure 期做 fail-closed 校验（仅限已存在目录，围绕 HOME/`/etc`/`~/.ssh`/`~/.aws`/`~/.gnupg` 的硬性拒绝表，加上针对嵌套根与包含 workspace 的根的 TOCTOU 防护）。
- 新增 per-call `sandbox=false` 逃逸（DANGEROUS，人工审批），在操作确需 host 访问时在 host 上运行单条命令；沙箱内前台失败且输出匹配写拒绝特征时，会追加 `[sandbox hint]`，由模型经正常审批路径重发该命令。
- 采用 read-real、write-sandbox 的 HOME 策略：`HOME` 保持真实 home，工具据此读用户真实配置/身份，同时 OS 沙箱拒绝其下的写入；只有写热点缓存和 `TMPDIR` 被重定向到可写 runtime 目录。
- 移除会破坏真实工作负载的 bash 工具 rlimit，并在 resume/rollback 时按当前 host 重新解析 runtime 指令。

## Plan 模式

- 把 plan-mode 子图折叠为持久化的 ReAct plan 状态标志，并围绕 `austere://plans/` 下的 per-session 命名 plan 文件重做交互。
- 规划会话通过 `write_plan(content, name?)` / `update_plan(old_string, new_string, replace_all)` 起草，用无参 `exit_plan_mode()` 提交：退出审批面板展示 plan 文件的当前内容，其审批即计划审阅。
- 会话 plan 文件指针在每次激活时重置、仅由一次成功的 `write_plan` 设置，从机制上保证当前会话写入计划前，陈旧内容永远无法被提交或预览。
- 把任务工具排除在 plan 模式的只读工具面之外，把 plan 起草静默为每次修订一行状态，并在退出时渲染已批准的计划。
- 用共享的 safety 与 truth 层加固 plan 模式 system prompt，并在批准退出后用 system reminder 推动计划执行。

## Runtime 与上下文

- 新增 system-reminder 注入机制，内置 tasks、interrupts、compaction、crash-recovery 的 provider。
- 加固 compaction，抵御嵌在 transcript 中的指令。
- 为 prompt-cache 前缀稳定性在上下文投影中保留历史图片，并用带上限的单图上下文成本估算和原始字节预算双轴限制（超预算时按最旧优先剥离）。

## 工具

- 把工具 diff 藏到持久化的 `display_diff` 通道后面，diff 仍在实时和 replay 中渲染，但不再给模型投影添噪。
- 加固文件系统写处理（原子写、git 元数据写升级），并在策略拒绝中消歧工具名。
- 为 `git_log` 增加 `from_ref` / `to_ref` 区间查询。
- 移除 `preview_update_file` 工具。

## Skill

- 内置 `code-review` skill，对工作区 diff 做正确性缺陷与简化/效率清理的审查。

## TUI 与交互体验

- 新增 Ctrl+V 粘贴剪贴板图片作为提示附件，含通过 interop 从 WSL 读取 Windows 剪贴板。Windows 上新增 Windows Terminal 安全的 Alt+V 快捷键（与 Ctrl+V 并存），并支持原始 PNG、drawing bitmap、WinForms、WPF 等图片回退格式。
- 把 transcript 渲染重做为统一的 ⏺/⎿ 块体系：执行输出为 command→⎿ 树带状态圆点、bash 命令与输出合并为一块、只读调用折叠为实时 overlay 与摘要、后台任务伴随工具压缩为一块。
- 把 `ask_user_question` 重做为实时多问题向导，并进一步优化：长问题内容换行对齐、保持当前选项与自定义输入光标可见、单个自定义答案自动推进。给 `web_search` / `web_fetch` 加上 bash 风格块、实时输出与审批。
- 把 plan 模式块重做为 ⏺/⎿ 并配安静的反馈记录，把 exit-plan 审批圆点对齐到最左输出边栏，并用固定宽度任务标记（保留完成态删除线）。重排实时任务面板布局与顺序，并重新设计常驻状态行样式。
- 用 ⏺ 圆点标记每段 assistant 文本首行，静默成功工具回显、保留错误响亮，去掉冗余工具名前缀，把 CJK/ASCII 混排的 markdown 行填满终端宽度，并让 CJK 用户历史消息自然换行（换行各行保留全角高亮）。
- 把 U+23FA 录制符号换成可移植的 U+25CF 实心圆点作为响应圆点。

## 文档

- 让参考文档与当前 runtime 行为对齐，同步沙箱架构边界 / git 元数据指引 / plan 结果显示契约，并重绘 README 演示 SVG 以匹配真实 TUI 渲染。
- 优化 communication 指引。

## 兼容性说明

- 仍然要求 Python 3.12。
- 发布产物仍为 Cython platform wheel，不是 pure Python wheel。
- 内置工具模式的默认值在 Linux/macOS 上改为 `sandbox`（无 OS 沙箱后端时自动降级为 `host`）。传 `--tool-mode host` 可强制回到旧默认。SDK/headless 默认仍为 `host`。
- 沙箱**不**隔离网络：host `127.0.0.1` 服务和外部主机仍可达。受控网络隔离是后续单独的一块。
- Windows 无 OS 沙箱后端：其隐式 CLI 默认直接选 host 模式，而 Linux/macOS 仍沙箱优先。Windows 剪贴板贴图也接受 Alt+V。
- `preview_update_file` 工具已移除；请用 `update_file`（人工仍可通过审批预览看到完整 diff）。
- run snapshot schema 不变；v0.5.0 保存的 run 无需迁移即可加载（暂停在已移除 plan 子图节点上的快照对 resume 会降级）。
- Rollback 仍然只能精确回滚 first-party filesystem `write_file` 和 `update_file` 记录到的 workspace mutation。

## 推荐发布前验证

打 tag 和发布前建议执行：

```bash
uv run pytest
uv run ruff check .
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```

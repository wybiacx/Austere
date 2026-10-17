# Austere v0.9.0 更新日志

发布日期：2026-10-17。项目版本 `0.9.261017`，Git tag `v0.9.261017`。

本次整理 `v0.7.0`（2026-08-15）以来的全部变更。功能对比基线为 `master` 的 `538a70d8`：
共 206 个提交、803 个文件变更；随后发布准备将项目版本更新为 `0.9.261017`。
0.8 曾在 `0a92b877` 写过发布准备说明，但没有单独发布或打 tag，其内容已并入本版。

[English](changelog.md) · [0.9.0 用户指南与升级说明](user_guide.md)

## 升级前必读

- **旧会话不兼容。** 快照格式从 v5 升到 v6，0.9.0 明确拒绝加载 v0.7.0 的 v5 会话，没有自动迁移器。
  升级前停止相关进程并备份持久化数据；需要继续旧会话时保留独立的 0.7.0 环境及数据副本。
  不要通过修改 schema 数字冒充迁移。
- **Python SDK 调用方式有破坏性变化。** `ask` / `Client` 的扁平配置关键字改为 `ClientConfig`，
  `AskResult` 改为 `TurnResult`，`SDKStatus` 改为 `TurnStatus`。旧调用和导入需要修改，
  迁移示例见[版本指南](user_guide.md#sdk-migration)。
- **压缩行为改变。** 工具结果 eviction 和 `/compact force` 已移除；现在使用无参数 `/compact` 做摘要压缩。
  启用自动压缩时，正数有效 `token_budget` 必须大于 40,000；`compact_threshold` 必须是 `(0, 1]`
  内的有限数。`token_budget <= 0` 可关闭自动触发，但不会扩大供应商实际上下文窗口。
- **`web_fetch` 调用协议改变。** 从返回网页 Markdown 改为 `web_fetch(query, url)` 问答。
  旧的 `max_chars` / `timeout` / `follow_redirects` 工具参数不再属于公开 schema；
  阅读服务配置放在 `setting.json` 的 `web_fetch` 段，回答会使用独立阅读模型。
- **计划模式不再是额外的只读工具隔离层。** 规划保留原有工具与普通审批、路径策略和沙箱。
  草稿不授权实施；`manual` / `auto_edits` 下提交计划需审核，`auto` 下默认自动批准，
  不能把计划模式描述为强制人审闸门。
- **主 agent 不再注册第一方 Git 工具。** `git_status` / `git_log` / `git_diff` / `git_show` / `git_refs`
  只保留给 explorer 子代理；主 agent 改用 shell 或委派 explore。显式配置的 MCP Git 工具不受影响。
- **运行依赖升级到新的大版本线**：`anthropic` 1.x、`openai` 3.x、`mcp` 2.x，LLM 与 MCP 传输改用 `httpx2`，
  新增 `websockets`。与 Austere 安装在同一环境、依赖旧版本这些包的其他代码需要单独检查。
- **Playwright 成为默认依赖。** 保留空的 `browser` extra，旧的 `austere[browser]` 安装写法仍可解析；
  浏览器本体仍不随安装下载，见[截图浏览器准备](../../doc/user_guide.md#截图浏览器准备)。
- **版本号与发布产物改变。** 版本号改为 `主.次.YYMMDD`（日期按 UTC+8），tag 为 `v<version>`。
  CI 默认产出纯 Python wheel（`py3-none-any`），不再默认产出 Cython 平台 wheel。

## 重点更新

- 全屏终端界面、可滚动会话历史、跨屏拖选复制、Ctrl+O 工具详情，以及带外框的面板与后台任务详情页。
- 回合运行中可用 `/steer <text>` 补充消息；会话内 `/model` 和 `/effort` 切换，自定义 persona 与随包角色。
- 新增 `austere-host`：通过 stdio JSON-RPC 把一个 SDK 会话开放给任意语言的宿主，附带生成的 TypeScript 类型。
- SDK 新增 steer、状态查询、宿主上下文与通知唤醒、计划模式、后台任务控制、模型切换、回滚恢复和资源根目录配置。
- 有界摘要压缩与 provider usage 校准；图片读取、缓存网页问答、会话提醒，以及
  `research-graph` / `chrome-screenshot` / `humanizer` / `minimax-tts` 技能。
- 改进 Windows 下的终端输入、拖选复制、shell UTF-8 输出与测试可移植性。

## 全屏 TUI 与交互

- stdin/stdout 均为 TTY 且 TERM 不是 dumb 时使用全屏备用屏；非 TTY 保留文本输出。
  会话历史支持滚轮、PageUp/PageDown、Ctrl+Home/Ctrl+End，上翻查看时新内容不抢阅读位置。
- 运行中的工具活动进入可滚动历史；Ctrl+O 切换摘要与详情，支持完整工具结果、后台输出状态与按需分页。
  输出保存失败或详情不可用时明确提示，不把聊天中的截断预览当成完整结果。
- 支持跨屏拖选并在释放后自动复制可见文字。本机写系统剪贴板，SSH 发送 OSC 52 请求，
  支持 tmux/screen 链路配置；`copy request sent` 不代表客户端已经接受复制。
- 审批、问答、模型选择与回滚在同一全屏会话内展示，停靠面板统一使用圆角外框；审批框以工具标题命名，
  长命令限制宽度，路径显示方式统一。
- 后台任务面板：Enter 或 →/l 打开任务详情页，显示完整命令或 brief、任务 ID 及最新日志尾部或子代理动作；
  ←/h 与 Esc 逐层返回，Tab 在两组之间循环切换。
- 文件读写的历史状态以项目符号显示并合并相邻条目；读取批次的活动细节默认收起，Bash 输出宽度上限为 100 列。
- 会话回放与实时显示共用一条渲染路径；安全审查结论、仍在运行的后台任务和重试提示改为持久记录，回放结果与实时一致。
- 所有面向用户的提示都经由 TUI 文案目录输出。完整日志写入 `<run-store>/logs/austere.log`，
  WARNING 及以上在终端显示为单行 `warning` 提示；CLI 启动的 stdio MCP 服务器 stderr 写入同目录 `mcp.log`。
- 保留 ANSI 输出样式，改进 Markdown 换行、间距及工具结果布局。
  clear、resume 和 rollback 替换会话展示，避免留下与当前会话不符的旧画面；resume 不再输出冗余状态行。
- 主输入框可在终端链路支持并成功协商时使用 Shift+Enter 换行；Ctrl+J 仍是可靠替代入口。
  不承诺所有终端、SSH 链路或 Windows 组合都支持物理 Shift+Enter。
- 剪贴板图片以 `[image #N]` 占位绑定本次提交；删除占位即丢弃，不将未发送附件悄悄带入下一条消息。

## steer、模型切换与角色

- 回合运行中按 Enter 输入 `/steer <text>`，会在安全边界把这段文字作为真实 user 消息注入当前回合；
  回合结束前未送达的 steer 以 `/steer ` 前缀退回输入框。空闲时的 `/steer` 作为普通消息发送并带上待发附件。
  steer 只在进程内待处理，不持久化。
- `/model` 在启动时已加载且启用的模型候选间选择模型、推理强度并确认；`/effort [value]` 只调整当前模型强度。
  不重新读取 settings，不联网发现模型，不发送收费探测；协议建议选项不保证远端接受。
- 切换保留会话及工具状态，仅对本进程有效，重启回到启动配置。运行中的子代理保持原模型。
- 主模型或摘要在任何 delta 前发生符合条件的参数拒绝时，可在同模型调整 `/effort` 后显式 `/resume`。
  不将鉴权、限流或网络错误都当成 effort 错误，也不自动重放已完成工具。
- 新增 `--prompt NAME`、`--list-prompts` 和 `prompts` 配置，随包提供 `security`、`intelligence`，
  `react` 保持默认。列表不启动模型会话；未知名称或损坏的自定义文件明确失败。
- 自定义 persona 整体替换默认角色文案，包括安全提示；固定身份和框架契约保留，程序权限机制不受影响。
  explorer 不继承主 persona。

## Python SDK

- 引入 `ClientConfig` 与 `TurnResult`，支持 `Client.stream()` / `resume_stream()`、异步审批与问答回调、
  `request_stop()`、每次执行的 timeout、`history()`、`save_run()`、`load_run()`、`resume()` 和 `new_run()`。
- `TurnResult` 的 messages/tool_calls/artifacts/usage 是本次执行增量，累计可见历史通过 `history()` 获取。
  包含 finish_reason、turn_id、duration_ms、can_resume、returned_steers 和结构化错误信息。
- 流使用 `async with` 和单消费者；`text_reset` 撤销失败尝试的文本，`message_completed` 是完整替换值。
  缓冲超过 1024 条或 8 MiB 时明确停止并报错，不静默丢事件。
- 默认无人审批即拒绝并停止；`on_denied="continue"` 需要有限 max_steps 或 timeout。
  审批/问答回调异常不会放行工具。SDK 默认仍为 `host` + `manual`，不是自动启用 OS 沙箱。
- 执行错误通过 `AustereExecutionError` 携带 partial_result；流先交付错误终态，再传播异常。
  timeout 包括交互等待，不包括 Client 启动；停止和超时不等于撤销副作用。
- 新增运行中能力：`steer()`（返回 `SteerResult`，流中有 `UserSteered` 事件）、同步 `status()`（`ClientStatus`）、
  随消息携带结构化 `HostContext`、`notify()` 与基于拉取的空闲唤醒（`wait_for_wake()` / `wake()` / `wake_stream()`）。
- 计划模式向嵌入方开放：`ClientConfig.auto_plan`、`review_plans_in_auto`，以及 `exit_plan_mode()`。
- 后台工作：`ClientConfig.background_explore` 与 `reminders`，`background_tasks()` / `kill_background_task()`
  以及 `BackgroundTaskStarted` / `BackgroundTaskFinished` 事件。
- 模型与恢复：`models()`、`reasoning_options()`、`set_model()`，以及 `rollback_recovery()` /
  `retry_rollback()` / `abandon_rollback()`。
- `ClientConfig.home`、`memory_root`、`skills_dirs` 可重定位 runs、memory 和全局 skills，不改变配置文件位置。
  以上新增均为增量接口，0.8 草稿中描述的接口没有被移除。
- 加固 MCP 资源生命周期、跨恢复轮的工具记录关联及失败批次恢复；关闭 Client 时释放唤醒监听。

## Austere Host

- 新增 `austere-host`（或 `python -m austere.host`）：无终端进程，以每行一个 JSON 对象的 JSON-RPC 2.0
  通过 stdio 承载一个 SDK 会话；多会话由宿主启动多个进程。stdout 只承载协议数据，日志与库输出写 stderr。
- 启动时发出 `host.ready`，列出协议版本与能力；当前协议版本为 `1`，新增方法或可选字段不提升版本。
- 覆盖回合命令与事件、审批/问答交互桥接、steer、通知与自动唤醒、后台任务、计划、模型切换和回滚恢复命令。
- 输出积压时降级为保留尾部而不是中断回合，阈值可用 `--output-*-kib` 参数调整。
- `austere/host/protocol.ts` 由 Python 协议定义生成，随 wheel 分发；接入示例见 `doc/host_example.ts`。
  协议契约见 [Host 协议](../../doc/host_protocol.md)。

## 上下文与运行可靠性

- 用统一摘要路径替代工具结果驱逐；主模型与摘要使用相同的有效上下文前缀，压缩不再剥离项目指令或更换 persona。
  摘要失败不提交新摘要、不删除原历史。
- 自动压缩同时受比例阈值和至少 40k token 余量约束；摘要最多进行一次纠正重试。
- 根据供应商报告的 usage 校准上下文估计，避免推理文本重复计数；压缩完成后刷新上下文用量。
- user 角色的历史写入统一经过一个注入入口，steer、通知与唤醒回合共用同一套回合开启步骤。
- 计划状态通过持久状态和去重提醒传递，工具 schema 与 prompt 前缀保持稳定；
  崩溃恢复保留已完成批次控制，已开始但无可靠结果的工具不盲目重试。
- 修复回滚并发竞态、后台任务结束归属与重复上报，以及子代理终止的重试状态。
- 启动时延迟加载 provider 与 MCP SDK，并批量读取索引状态，减少冷启动开销；长上下文下提交回显延迟保持平稳。

## 工具、资源与后台工作

- `read_file` 识别 PNG/JPEG/GIF/WebP，单图上限 10 MiB；主模型显式 `vision=true` 时作为视觉输入，
  否则只返回元数据。
- `web_fetch` 使用隔离阅读器回答自包含问题，不继承主会话历史、工具、记忆或项目指令。
  网页材料按 run 缓存并可在恢复后复用；答案不缓存。支持本地、内网和公网 HTTP(S)，仅跟随同主机重定向；
  不支持 PDF、图片或本地文件。网络能力不是严格 SSRF 隔离边界。
- 新增 `reminder_create` / `reminder_list` / `reminder_cancel`，只在交互 TTY 且 auto-wake 开启时提供。
  提醒不是持久定时服务，也不授权后续操作；退出、clear、load、rollback 使其失效，恢复不重建。
- explore 的委派范围明确为事实与证据收集；最终审查、诊断和设计判断由主 agent 完成。
  只读子代理不再获得 `shell_output`。
- 工作区外的 `update_file` 在界面和回放中保留审阅过的 diff；结果仍不受追踪、不可回滚。
- 前台 bash 输出通过独立句柄读取，实时工具输出增量有字节上限。

## Windows

- 启动 shell 时使用隔离的 UTF-8 控制台，不改写命令、不加载 profile；无效 UTF-8 会被报告，同时保留进程状态和原始日志。
- 保留持久化输出的 UTF-8 字节与换行符；终端输入保留 Shift+Enter 等修饰键、带修饰的导航键与功能键，
  并恢复原生鼠标拖选复制。
- 以上修复有源码回归与 Windows 自动化验证，但不等同于所有物理终端的验收；剩余边界见
  [已关闭的 issue 记录](../../doc/issues/README.md)中各条的验证说明。

## 内置技能与文档

- 新增 `research-graph`：以可移植、标准库脚本维护证据、假设和调查任务，支持有限反事实及条件场景计算，
  输出 JSON/Markdown/Mermaid/HTML。研究图不参与会话 `/rollback`。
- 新增 `chrome-screenshot`：使用 Playwright 配套 Chromium 检查本地文件或回环服务，不再要求安装 Google Chrome。
  浏览器下载需批准并使用持久缓存；Linux 系统依赖由用户手动安装。静态截图不代表交互已验证。
- 新增 `humanizer`（中英文及混排润色）与 `minimax-tts`（MiniMax 文本转语音，需相应凭据）。
- 新增 `austere://skills/<name>/...` 技能资源读取，随包提供技能脚本、参考资料和阅读器资源。
- 新增持续维护的用户指南、SDK 示例、Host 协议、研究图文档和 `doc/issues/` 问题记录；旧版指南保留为历史快照。

## 架构

- 强制 `core`、`app`、`api`、`tui`、`host` 之间的导入方向，并以 AST 测试守护；TUI 只经由 `austere.app` 访问内核。
- `AgentRuntimeV2` 拆分为独立的运行时服务，CLI 与 headless 工厂共用同一套装配；REPL 与 TUI 共用斜杠命令目录。
- app 只从 core 的包入口导入名称。这些是内部结构调整，公开 SDK 以 `austere` / `austere.api` 的导出为准。

## 构建与发布

- 源码要求仍为 Python ≥ 3.12。默认构建纯 Python wheel（`py3-none-any`）；`--cython` 或
  `AUSTERE_BUILD_CYTHON=1` 时构建 CPython 3.12 / Linux x86_64（manylinux_2_28）编译 wheel。
- 本地构建和 CI 在干净环境安装 wheel 后执行运行检查，覆盖 SDK adapter、MCP、Host 子进程等关键路径。
- 版本号为 `主.次.YYMMDD`，tag 流水线校验 tag 与项目版本一致，并要求存在对应的发布说明目录。
- 项目以 MIT 许可证发布，许可证文件随包分发。

## 已知问题

- Windows 终端输入中的补充平面字符（如部分 emoji）可能未合并 UTF-16 代理对，导致提交时 UTF-8 编码失败。
  见 [issue 记录](../../doc/issues/open/2026-10-17-windows_input_surrogate_pairs.md)。
- 物理终端、客户端剪贴板、SSH/tmux 链路与 Windows 终端组合无法由模拟测试完整证明，
  遇到差异时请参照 [TUI 契约](../../doc/tui_contract.md)报告具体终端和链路。

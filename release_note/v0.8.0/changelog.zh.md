# Austere v0.8.0 更新日志

状态：发布准备中，尚未发布；正式发布日期与平台产物待确认。

> 0.8 未单独发布，内容已并入 [v0.9.0](../v0.9.0/changelog.zh.md)。本文保留为历史快照。

本次整理 `v0.7.0`（2026-08-15）以来的变更。功能对比基线为 `master` 的
`f5f03b23`：共 78 个提交、538 个文件变更；随后发布准备将项目版本更新为 `0.8.0`。

[English](changelog.md) · [0.8.0 用户指南与升级说明](user_guide.md)

## 升级前必读

- **旧会话不兼容。** 快照格式从 v5 升到 v6，0.8.0 明确拒绝加载 v0.7.0 的 v5 会话，没有自动迁移器。
  升级前停止相关进程并备份持久化数据；需要继续旧会话时保留独立的 0.7.0 环境及数据副本。
  不要通过修改 schema 数字冒充迁移，也不要将“备份可供旧版本恢复”理解为“新版可直接加载”。
- **Python SDK 调用方式有破坏性变化。** `ask` / `Client` 的扁平配置关键字改为 `ClientConfig`，
  `AskResult` 改为 `TurnResult`，`SDKStatus` 改为 `TurnStatus`。旧调用和导入需要修改，
  迁移示例见[版本指南](user_guide.md#sdk-migration)。
- **压缩行为改变。** 工具结果 eviction 和 `/compact force` 已移除；现在使用无参数 `/compact` 做摘要压缩。
  启用自动压缩时，正数有效 `token_budget` 必须大于 40,000；`compact_threshold` 必须是 `(0, 1]`
  内的有限数。`token_budget <= 0` 可关闭自动触发，但不会扩大供应商实际上下文窗口。
- **`web_fetch` 调用协议改变。** 从返回网页 Markdown 改为 `web_fetch(query, url)` 问答。
  旧的 `max_chars` / `timeout` / `follow_redirects` 工具参数不再属于公开 schema；
  阅读服务配置放在 `setting.json` 的 `web_fetch` 段，回答会使用独立阅读模型。
- **计划模式不再是额外的只读工具隔离层。** 规划保留原有工具与普通审批、路径策略和沙箱，
  不再切到旧 planner profile 或只读白名单。草稿不授权实施；`manual` / `auto_edits` 下提交计划需审核，
  `auto` 下会自动批准，不能把计划模式描述为强制人审闸门。

## 重点更新

- 全屏终端界面、可滚动会话历史、跨屏拖选复制，以及 Ctrl+O 工具详情。
- 会话内 `/model` 和 `/effort` 切换，自定义 persona 与随包角色。
- SDK 流式事件、异步审批与问答、停止/超时和会话生命周期 API。
- 有界摘要压缩与 provider usage 校准，维持规划和压缩期间的稳定 prompt 前缀。
- 图片读取、缓存网页问答、会话提醒，以及 `research-graph` / `chrome-screenshot` 技能。

## 全屏 TUI 与交互

- stdin/stdout 均为 TTY 且 TERM 不是 dumb 时使用全屏备用屏；非 TTY 保留文本输出。
  会话历史支持滚轮、PageUp/PageDown、Ctrl+Home/Ctrl+End，上翻查看时新内容不抢阅读位置。
- 运行中的工具活动进入可滚动历史；Ctrl+O 切换摘要与详情，支持完整工具结果、后台输出状态与按需分页。
  输出保存失败或详情不可用时明确提示，不把聊天中的截断预览当成完整结果。
- 支持跨屏拖选并在释放后自动复制可见文字。本机写系统剪贴板，SSH 发送 OSC 52 请求，
  支持 tmux/screen 链路配置；`copy request sent` 不代表客户端已经接受复制。
- 审批、问答、模型选择与回滚在同一全屏会话内展示；审批面板按内容和终端尺寸调整，
  滚动时保留边框，并改善长命令、文件预览和完整审阅内容的显示。
- 保留 ANSI 输出样式，改进 Markdown 换行、间距及工具结果布局。
  clear、resume 和 rollback 替换会话展示，避免留下与当前会话不符的旧画面。
- 主输入框可在终端链路支持并成功协商时使用 Shift+Enter 换行；Ctrl+J 仍是可靠替代入口。
  不承诺所有终端、SSH 链路或 Windows 组合都支持物理 Shift+Enter。
- 剪贴板图片以 `[image #N]` 占位绑定本次提交；删除占位即丢弃，不将未发送附件悄悄带入下一条消息。

## 模型切换与角色

- `/model` 在启动时已加载且启用的模型候选间选择模型、推理强度并确认；`/effort [value]` 只调整当前模型强度。
  不重新读取 settings，不联网发现模型，不发送收费探测；协议建议选项不保证远端接受。
- 切换保留会话及工具状态，仅对本进程有效，重启回到启动配置。运行中的子代理保持原模型；
  后续默认继承主模型的子代理不继承主会话临时 effort。
- 主模型或摘要在任何 delta 前发生符合条件的参数拒绝时，可在同模型调整 `/effort` 后显式 `/resume`。
  不将鉴权、限流或网络错误都当成 effort 错误，也不自动重放已完成工具。
- 新增 `--prompt NAME`、`--list-prompts` 和 `prompts` 配置，随包提供 `security`、`intelligence`，
  `react` 保持默认。列表不启动模型会话；未知名称或损坏的自定义文件明确失败。
- 自定义 persona 整体替换默认角色文案，包括安全提示；固定身份和框架契约保留，程序权限机制不受影响。
  需要默认保密、危险操作提示等行为时，必须在自定义文件中明确写出。explorer 不继承主 persona。

## Python SDK

- 引入 `ClientConfig` 与 `TurnResult`，支持 `Client.stream()` / `resume_stream()`、异步审批与问答回调、
  `request_stop()`、每次执行的 timeout、`history()`、`save_run()`、`load_run()`、`resume()` 和 `new_run()`。
- `TurnResult` 的 messages/tool_calls/artifacts/usage 是本次执行增量，累计可见历史通过 `history()` 获取。
  新增 finish_reason、turn_id、duration_ms、can_resume 和结构化错误信息。
- 流使用 `async with` 和单消费者；`text_reset` 撤销失败尝试的文本，`message_completed` 是完整替换值。
  缓冲超过 1024 条或 8 MiB 时明确停止并报错，不静默丢事件。
- 默认无人审批即拒绝并停止；`on_denied="continue"` 需要有限 max_steps 或 timeout，取消或问题未回答仍停止。
  审批/问答回调异常不会放行工具。SDK 默认仍为 `host` + `manual`，不是自动启用 OS 沙箱。
- 执行错误通过 `AustereExecutionError` 携带 partial_result；流先交付错误终态，再传播异常。
  timeout 包括交互等待，不包括 Client 启动；停止和超时不等于撤销副作用。
- 加固 MCP 资源生命周期、跨恢复轮的工具记录关联及失败批次恢复。
  `load_run()` 只加载明确 run ID，不自动执行；是否能续跑由 can_resume 决定。

## 上下文与运行可靠性

- 用统一摘要路径替代工具结果驱逐；主模型与摘要使用相同的有效上下文前缀，压缩不再剥离项目指令或更换 persona。
  摘要保留原生生成设置，失败不提交新摘要、不删除原历史。
- 自动压缩同时受比例阈值和至少 40k token 余量约束；摘要最多进行一次纠正重试，
  不靠拆分输入、无限重试或静默切换小窗口掩盖容量问题。
- 根据供应商报告的 usage 校准上下文估计，避免推理文本重复计数；压缩完成后刷新上下文用量。
- 改善 Responses 协议字段序列化、兼容推理历史保留，以及中断、恢复和边界错误处理。
- 计划状态通过持久状态和去重提醒传递，工具 schema 与 prompt 前缀保持稳定；
  崩溃恢复保留已完成批次控制，已开始但无可靠结果的工具不盲目重试。

## 工具、资源与后台工作

- `read_file` 识别 PNG/JPEG/GIF/WebP，单图上限 10 MiB；主模型显式 `vision=true` 时作为视觉输入，
  否则只返回元数据。图片内容和 artifact 恢复路径得到加固。
- `web_fetch` 使用隔离阅读器回答自包含问题，不继承主会话历史、工具、记忆或项目指令。
  网页材料按 run 缓存并可在恢复后复用；答案不缓存，同一材料的新问题仍单独回答。
  无 TTL 的缓存不是“每问一次都重新抓取”，长页阅读不完整时需保留限制说明。
- 网页获取支持本地、内网和公网 HTTP(S)，保留原 scheme，仅跟随同主机重定向；跨主机需明确重新获取。
  不支持 PDF、图片或本地文件。网络能力不是严格 SSRF 隔离边界。
- 新增 `reminder_create` / `reminder_list` / `reminder_cancel`，只在交互 TTY 且 auto-wake 开启时提供。
  支持一次性和有限重复；忙时仅保留一条待投递，不补发错过周期，到期不保证精确执行。
- 提醒不是持久定时服务，也不授权后续操作：stop 保留提醒，退出、clear、load、rollback 使其失效，恢复不重建。
- explore 的委派范围明确为事实与证据收集；最终审查、诊断和设计判断由主 agent 完成，
  避免把子代理摘要直接当作最终裁决。

## 内置技能与文档

- 新增 `research-graph`：以可移植、标准库脚本维护证据、假设和调查任务，支持分轮调查、有限反事实及条件场景计算，
  输出 JSON/Markdown/Mermaid/HTML。研究图不是新的生产工具或公共 SDK，也不参与会话 `/rollback`。
- 新增 `chrome-screenshot`：使用 Playwright 和已安装 Google Chrome 检查本地文件或回环服务，
  采用隔离浏览器上下文，不复用日常登录态。`browser` extra 为可选依赖，不自动下载或替换浏览器；
  静态视口截图不代表交互、动画或全页滚动已验证。
- 新增 `austere://skills/<name>/...` 技能资源读取，随包提供技能脚本、参考资料和阅读器资源。
- 新增持续维护的用户指南、SDK 示例和研究图文档，整理配置与开发参考；旧版指南保留为历史快照。

## 构建与发布边界

- 源码要求仍为 Python ≥ 3.12；发布仍使用 Cython 平台 wheel，不是 pure Python wheel。
  当前 CI 只构建 CPython 3.12 / Linux x86_64，不能据此宣称覆盖其他平台或 ABI。
- Cython 构建依赖限制为 `>=3,<3.3`；package-data 增加角色 Markdown 与可移植技能资源。
  `__init__.py`、顶层入口和技能脚本有明确源码保留规则，并非所有 Python 文件都被编译。
- 本地构建和 CI 增加干净环境的已安装 wheel runtime smoke，验证编译后关键路径；源码 pytest 不替代产物验证。
- 本次准备不构建 wheel、不提交、不打 tag、不推送、不上传。后续需完成目标平台构建、真实终端检查，
  确定发布日期，并另行授权正式发布。验证命令与待办见[版本指南](user_guide.md#release-checklist)。

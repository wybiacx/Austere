# Austere v0.7.0 更新日志

发布日期：2026-08-15

本次发布包含自 `v0.6.0` 以来的变更，并将发布元数据更新为 `v0.7.0`。

## 重点更新

- 新增 `explore` 工具：**只读探索子 agent**，复用完整 headless runtime、工具面收窄为只读、无人类信道，回流的是结论而不是原始文件内容。交互式 tty 下默认后台派生、可并行探索，答案落到 `austere://subagent/<task-id>.md`，完成时主动通知主 agent。
- 把后台工作做成一等公民：后台 bash/shell 任务退出**主动推送通知**（无需轮询），空闲的 REPL agent 会被自动唤醒（`--no-auto-wake` 可关），后台任务以可聚焦的**状态行芯片**呈现，并有键盘驱动的面板可以终止任务（连按两次 `x`）。
- 为上下文管理新增**工具结果驱逐层**：过大的陈旧工具结果通过持久化的驱逐标记在上下文投影中被 stub 掉；`/compact` 改为分级执行（先驱逐，仍超阈值才做 LLM 压缩，`/compact force` 保留旧行为）。
- 把 LLM 流式重试收敛到单一决策点，配以**分级退避梯度**、`Retry-After` 支持、mid-stream 重启和可配置的 `retry_delays` 运行时旋钮。
- **审批模式从四档简化为三档**：`manual` → `auto_edits` → `auto`。`fs_auto` 与 `fs_auto_safety` 已移除；只有 `auto_edits` 会跑 LLM 安全审查，`manual` 把每一条够门槛的命令都交给人工。
- 围绕三个平级 token 层（`theme.py` / `keys.py` / `messages/`）重建 `austere/tui/`：文案外置为目录、新增渲染快照基线设施与结构性 meta 测试，并重新设计了启动横幅、上下文用量表和 live region。
- 新增 GitLab CI 流水线为 wheel 打包把关，并把测试套件重排为与源码包边界对齐。

## 探索子 agent

- 新增 `explore` 工具（`READS_FS`，category `subagent`），参数为 `task`、`expected_output` 和 `task_summary`（仅用于展示的标签，永不发给子 agent）。子 agent 跑的是完整 headless runtime，但工具面收窄为 `SAFE` / `READS_FS`——可以读文件、grep、列目录，不能写入、执行命令、联网、询问用户，也不能再派生子 agent（嵌套在结构上被封死）。
- 子 agent 使用常驻的 `explorer` prompt profile，指令 bundle 只有环境 + AGENTS.md，加上其自身工具列表所蕴含的读取/git 指导：没有 memory、skills 和 task 工具。需要审批的调用被自动拒绝并以观察结果回流，一次拒绝不会让子 run 死掉。
- 后台派生由前端开关 `subagent_background` 门控，只在交互式 tty CLI 下开启（headless / SDK / 管道输入保持同步，`HeadlessRuntimeConfig.subagent_background` 是嵌入方唯一的 opt-in）。开启时 `run_in_background` 默认为 true，派生在全新上下文里作为 asyncio 任务运行，完成通知复用后台通知的那套纪律——并且与 bash 不同，plan 模式下照常投递。
- 答案以只读形式持久化到 `austere://subagent/<task-id>.md`（后台与同步派生都落盘）且跨 compaction 存活，结论离开上下文后可以重新读取而不必重跑探索。完成通知内联上限 2048 字符 / 15 行，超出则给出预览与 URI。
- 新增 `subagent_kill`（校验所有权、不进 planner 列表）供模型使用，用户侧则是状态行面板的 `x`×2。用户 stop 永不杀掉后台子 agent；任务不跨 resume 存活，孤儿任务会被核销为一次性的丢失提示。
- 墙钟是唯一的派生级预算：`subagent.timeout_seconds`（默认 1200）与 `subagent.max_concurrent`（默认 8，仅后台）。子 agent 专属的 `max_steps` 被移除——步数并不是好的成本代理——取而代之的是 75% / 90% 两级一次性收尾提醒。超时的子 agent 仍会带着部分发现、已探索足迹和诚实的状态回流。
- `setting.json` 新增 `subagent` 段（`provider`、`model`、`timeout_seconds`、`max_concurrent`）；模型选择缺省继承主会话，key 解析懒化，缺 key 不会阻断启动。

## 后台任务与 REPL 交互

- 后台 bash/shell 退出现在通过单一排空源和单一提醒构造器主动通知模型，覆盖全部投递路径（turn 开始、工具批次、唤醒轮）；该通知是持久化事件，replay 与 resume 都能保留。
- 后台任务退出会唤醒空闲的 REPL agent，完成结果不必卡到下一条用户消息；`--no-auto-wake` 可关闭唤醒，让通知搭下一轮的车。
- `bash_output` / `shell_output` 新增阻塞参数 `wait`（秒，上限 120），用于后台结果变成必需时的一次性等待。被取消的读取对任务状态是 no-op。
- 新增用户主动终止后台任务：状态行面板第一次 `x` 武装、第二次执行。残余日志落到 `austere://tool-output/`，并以一次性提示告诉模型该任务被用户终止；模型侧终止则静默（模型自己知道），已退出的任务拒绝终止并保留其完成通知。
- 状态行新增后台任务芯片与键盘导航：`↓` 聚焦第一个芯片，`←` / `→` 循环，`Enter` 展开模态面板（`↑↓` / `jk` 选择、`1`-`9` 跳行、`x`×2 终止），`Esc` 返回。展示是纯 peek：瞥一眼绝不会消费输出或吞掉通知；芯片聚焦时输入框光标隐藏。
- 空闲时第二次 `Ctrl+C` 才确认退出（第一次清空输入行并武装确认）；turn 执行中 `Ctrl+C` 停止当前轮。
- 空闲时连按两次 `Esc` 触发 `/rollback`，回滚成功后把被回滚的那条用户输入回填到输入框，方便改了再发。

## 上下文与压缩

- 新增工具结果驱逐（microcompaction）：合格的工具结果（结果文本 ≥ 2000 字符）在上下文投影中被替换为确定性的 stub，保留工具调用、状态和找回路径（有持久化 URI 时提示用 `read_file` 取回）。history、journal、replay 和 rollback 仍保有完整数据。
- 驱逐被记录为持久化的 `EVICTION` history 标记（带显式 floor item id），写入方只有两处——gate/engine 节点边界与 `/compact` 的第一级——且只通过上下文投影中的 `apply_evictions` 生效。
- 自动驱逐带滞后水位（淘汰到压缩触发线的 50%）并豁免最近尾窗（token 预算的最后 25%），当前 turn 的工作集永远不会被 stub。
- `/compact` 改为分级：先淘汰所有合格的陈旧工具结果，仍超触发线才跑 LLM 压缩（否则报告并跳过，同时照常落盘 checkpoint）。`/compact force` 跳过分级直接全量压缩。
- turn-finished 标记改为持久化，并在 resume / rollback 时重放；一轮里只剩后台通知时语义 replay 也得以保留。
- 把 system reminder 更名为 **runtime reminder**（信封 `<runtime-reminder>`，元数据键 `runtime_reminder`）。旧名与其它 agent 产品的 system-prompt 约定撞车，且误导为属于 system prompt 层——它们其实是运行时注入的对话消息。序列化键直接改名，不保留旧键兼容分支。

## LLM 可靠性

- 流式重试 / 重启 / 暂停的决策现在只属于 `generate_stream_with_retries`，provider 只负责把带内流错误规范化。内置退避梯度为 `1, 2, 5, 5, 15, 15, 15, 30, 30` 秒（9 次重试 / 10 次尝试）——梯度长度**就是**重试预算。
- 响应带 `Retry-After` 时优先采用（支持秒数与 HTTP-date，封顶 60 秒）。首个 delta 之后的重试采取丢弃重发，并发出 `retry_reset` chunk，累积 delta 的节点必须据此清空缓冲；`LLM_RETRYING` 是持久化事件，replay 会丢弃被作废的 delta。
- 新增 `retry_delays` 运行时旋钮（正有限秒数数组；写在 `setting.json` 的 provider `defaults` 或 model 级，或经 SDK 显式参数传入——没有 CLI flag）。
- 加固 REPL 唤醒轮，一次失败的 turn 不再能拖垮进程；并让 resume 菜单与真正可加载的 run 对齐。
- `/stats` 新增按节点的耗时统计（每节点 count / total / avg / max），用于 run 性能分析。

## 工具

- Git 工具新增侦察模式与上下文经济：`git_diff` 的 `stat=true`（numstat 摘要）、`git_show` 的 `stat=true`（元数据 + 直方图，不含 patch）、`git_log` 的 `include_body` 默认 false、超大输出自动降级为文件级摘要并附表面中立的再查询提示，`max_count` 封顶 100。
- 任一 git 工具的 `repo_path` 指向 workspace 之外都会升级为 `DANGEROUS`（需人工审批），与文件系统工具共用同一套包含性原语；子 agent runtime 还会把发现到的 git root 限制在 workspace 内，堵死向上游走的通道。
- `web_fetch` 新增总墙钟时限（单次操作超时的 3 倍，夹在 30–90 秒），覆盖重定向、慢滴 body 读取与提取开始，不再只靠单次 socket 超时。
- bash 的后台化指导改为按"是否依赖结果"判断，而不是按命令类别：需要结果才能继续时，就用足够大的 timeout 在前台跑。
- 读取/搜索指导在优先使用专用文件系统与 git 工具的同时，明确给出 shell 逃逸口（跨行模式、超过结果上限的穷举枚举、按修改时间/大小发现文件、非 UTF-8 内容）。
- 裸 `wc` 归类为只读 bash 前缀、免审批；读取内容的命令（`cat` / `rg` / `grep`）刻意不进这张表，以免绕过文件系统工具的越界门控。
- 工具结果通道保持分离：`display_diff` / `display_metadata` 是仅 UI 通道、不进 LLM 投影，`provider_metadata` 是 provider 协议数据、会被投影。

## 审批

- 审批模式现为三档：`manual` → `auto_edits` → `auto`（Shift+Tab 或 `/approval` 循环切换）。`auto_edits` 自动放行文件读写，并且是**唯一**跑 LLM 安全审查的档位；`auto` 自动放行一切需审批的调用（`USER_INPUT` 除外）。
- `manual` 不再调用审查模型：每条到达审批门槛、且不是用户已记忆 bash 前缀的命令都交给人工。已记忆前缀在所有档位通用，硬 DENY 黑名单在任何模式下都先于审批拒绝。
- 安全审查按命令是否真正被沙箱围栏选择 host 或 sandbox 收窄档；其提示词现在要求把 workspace 外读取（含 `../` 或先切目录再读）、凭据类文件（`~/.ssh`、`~/.aws`、私钥、`.env`）与环境变量 dump 判为至少 `uncertain`——命令输出会进模型上下文并发往 LLM 服务商，只读也是数据暴露。
- 审查失败、超时或输出不可解析一律降级为人工审批，绝不自动放行。审查是减少鉴权次数的便利过滤器，不是安全边界。

## Python SDK

- `SDKUsage` 新增 `cache_hit_tokens`、`cache_miss_tokens`、`cache_write_tokens`，跨 provider 字段拼写做了归一（provider 不报 miss 时由 prompt − hit 推导）。
- 新增公共 helper `result_from_run`，SDK 成功路径与 app 层嵌入方（子 agent 派生执行器抽取部分结果）共用。
- `ask` / `Client` 新增 `compact_threshold` 与 `retry_delays` 关键字。

## TUI

- 围绕三个平级 token 层重建包结构——`theme.py`（颜色、字形、分隔符）、`keys.py`（键位写法及其绑定）、`messages/`（文案）——`blocks/` `layout/` `markdown/` `messages/` `tools/` 为纯 renderable 生产者，块装配唯一构造点在 `blocks/result.py`，有状态层拆分为 stream / live / controls。
- 用户可见字符串移入 `austere/tui/messages/<locale>/`，渲染层只持有 key，复数 / 时态 / 时长 / 截断规则归 `layout/counting.py` 与 `layout/text.py`。随包提供 `en` 与部分翻译的 `zh_CN` 目录；locale 旋钮已裁决但**尚未接线**（`resolve_locale(None)` 恒返回 `en`）。
- console 不再解析 Rich markup：裸 `str` 是数据，`[...]` 按字面打印，不会被当作样式标签吃掉。
- 重新设计启动横幅（两条固定提示 + 一条轮换提示，顶格排版，accent 竖条），并把键位名统一为小写（`esc`、`ctrl+j`、`shift+tab`、`alt+v`）。
- 上下文用量表重设计为连续的 `━`/`─` 进度条加百分比、三级配色，并在 turn 进行中实时刷新（不再只在 turn 边界更新），窄终端下自动降级为纯百分比乃至完全隐藏。
- live region 现在会说明工具正在做什么、做了多久：脉动 `●` + 工具名、正在执行的命令、该工具自身的耗时与输出尾部，下方是 `Working · 12s · esc stop` 的 spinner 行。
- `ask_user_question` 向导的自定义答案行获得输入框的完整编辑键（Home/End、按词移动与删除、`Ctrl+K` / `Ctrl+U`），多行粘贴折叠为一行并给出明确提示，不再在第一个换行处被截断。
- 统一工具块的 glyph 与 gutter 语法（命令 → `⎿` 输出，参数与 diff 挂 `│`），turn 结束标记按结局分色，失败块正文恢复可读正文色（红色只留给头行与左轨），explore/子 agent 块并入合并块语法，并把带项目符号的单行工具块与紧凑行分开。
- 修复 turn 边界破坏 scrollback 与会话状态的问题，给 `write_file` 结果预览加上限但不隐藏写入侧，并修掉一批配色、间距与换行选项布局缺陷。
- `/rollback` 不再往 scrollback 里留输出：预览移入范围选择菜单的瞬态 header，只回滚会话时成功后不打回执（重放的对话本身就是回执），真正恢复了文件才留一行；冲突行不再被截断，被拦下时会点名 `--force` 将覆盖哪些文件。
- 新增渲染快照基线设施（`uv run python -m tests.helpers.tui_snapshot`）与覆盖守恒测试，以及守护既定设计不变量的结构性 meta 测试。

## 文档、构建与测试

- 把始终注入的 agent 文档合并进 `AGENTS.md`，新增 `doc/tui_contract.md`、`doc/test_suite_layout.md`、`doc/gitlab_ci.md`；重写 `doc/prompt_governance.md`，并让参考、架构与前端文档重新与代码对齐。
- 新增 `doc/notes/` 作为**非权威**归档（`proposed/` / `implemented/` / `archived/`）存放设计笔记与已落地的方案——压缩策略与 subagent 设计笔记现在在这里；同时下线四份符号已不存在的一次性 plan 文档，并删除已漂移的 `doc/v2_current_structure.md`。
- 把 `README.md` 精简为用户入口并按语言拆分（英文 `README.md` + 新增 `README_ZH.md`）；被移除的内容各有归宿：本次发布的用户指南、`doc/agent_reference.md`、`doc/v2_architecture.md`、`doc/setting_json/README.md`。
- 新增 GitLab CI 流水线（`verify` → `build` → `release`）为 wheel 打包把关，以及 `scripts/check_version_tag.py` 校验发布 tag 与打包版本一致。`build:wheel` 只在 tag 上自动触发，MR 上是手动 job，因此改动打包相关文件（`setup.py`、package-data、内置 skill 数据）的 MR 需要手动点一次。
- 把 `tests/` 重排为镜像源码边界（`tests/core/<module>/`、`tests/app/`、`tests/api/`、`tests/tui/`、`tests/integration/`），按行为拆分过大的测试模块，并搬迁共享 LLM helper 与 playground 脚本。
- 按项目行宽 120 重新格式化代码，并把 `AgentRuntimeV2` / `app/runtime.py` 拆分为职责模块。

## 兼容性说明

- 仍要求 Python 3.12。
- 发布产物仍是 Cython platform wheel，不是 pure Python wheel。
- **审批模式有变**：`fs_auto` 与 `fs_auto_safety` 不再存在，请改用 `auto_edits`（自动放行文件读写并对命令做安全审查）——SDK 调用方传 `approval="fs_auto"` / `"fs_auto_safety"` 需要更新；`manual` 与 `auto` 名称不变。
- `manual` 不再跑 LLM 安全审查；如果你依赖 `fs_auto_safety` 的 `safe` 一次性放行，请切到 `auto_edits`。
- runtime reminder 取代 system reminder，包括序列化元数据键，且不保留旧键兼容。
- `subagent.max_steps` 设置项已移除，残留键会被忽略且不报错。确需步数闸时，请用子 agent 自己 provider/model 下的通用 `max_steps` 运行时旋钮。
- 只有能消费完成通知的前端才会后台派生子 agent，即交互式 tty CLI。headless / SDK / 管道输入保持同步，除非设置 `HeadlessRuntimeConfig.subagent_background`；公开的 `Client` 不暴露该开关。
- 后台任务（bash 与子 agent）都不跨 resume 存活；resume 的 run 会把孤儿子 agent 任务核销为一次性提示。
- 默认工具模式不变：Linux/macOS 为 `sandbox`（无后端时降级 `host`），SDK/headless 为 `host`。沙箱仍不隔离网络。
- run 快照 schema 未变；v0.6.0 保存的 run 无需迁移即可加载。
- rollback 仍只能精确还原 first-party filesystem `write_file` / `update_file` 的 workspace 变更。

## 建议的验证

打 tag 与发布前：

```bash
uv run pytest
uv run ruff check .
uv run python scripts/check_version_tag.py v0.7.0
uv run python scripts/build_wheel.py --out-dir build/wheel-check
```

# Austere 当前用户指南

本文随当前源码更新，不是某个发行版的快照。使用旧版 wheel 时，应查看对应
[版本资料](../release_note/)；开发契约见[运行时参考](agent_reference.md)。

## 阅读入口

- [安装与启动](#安装与启动)：首次运行、凭据和工作区。
- [日常交互](#日常交互)：输入、图片、复制与命令。
- [模型与推理强度](#model-switching)：`/model`、`/effort` 和参数拒绝后的恢复。
- [计划与审批](#计划与审批)：什么时候执行、如何控制权限。
- [停止、恢复与回滚](#停止恢复与回滚)：保留了什么、不能撤销什么。
- [后台工作](#后台工作)：任务、explore 和会话提醒。
- [扩展与 SDK](#扩展与-sdk)、[常见问题](#常见问题)。

## 安装与启动

### 安装与第一次对话

从 [README 快速开始](../README_ZH.md#快速开始) 选择安装命令。安装脚本从 GitHub Release 获取通用 wheel 和 `austere.sha256`，校验下载内容后安装。运行前可先下载并检查脚本。若使用可信镜像，将 `AUSTERE_RELEASE_URL` 设为同一版本下包含清单和 wheel 的 HTTPS 目录，另从可信位置获取脚本。此选项不改变 uv、Python 或依赖的下载源。

1. 在目标项目打开新终端，运行 `austere`。若找不到命令，请使用安装脚本打印的完整路径，或执行 `uv tool update-shell` 后重开终端。
2. 英文向导中，按发放密钥的平台选择 **Service**。选择相应的地区及站点。接入中转站或自建服务时，选择 **Custom** 和对应接口，填写 API 根地址，不追加具体的请求路径。远程服务使用 HTTPS，本机回环地址允许 HTTP。
3. 检查显示的服务地址，粘贴 **API key**，按回车。输入时没有回显。输入服务控制台显示的 **Model ID**。若有方括号中的建议值，可直接按回车采用。
4. 确认 **Save settings?** 后进入会话。输入「请回复你好」，出现模型回复即可确认连接。向导本身不发送测试请求。保存前可按 Ctrl+C 取消。
5. 重新运行 `austere` 会沿用配置。在终端用 `austere init` 可以主动重配，保存后退出。更换同一向导服务的密钥会影响共用它的模型和 SDK 应用。详见[凭据与优先级](setting_json/README.md#连接与鉴权)。

已有默认服务或可用的内置 DeepSeek 凭据、指定了 `--provider` / `--model`、恢复会话或管道输入时不会自动弹出向导。配置损坏时先按提示修复文件。若需更新安装，重新运行对应安装命令，用户配置会保留。

在 macOS 和 Linux 上，首次启动会在初始化默认日志前以 `0700` 创建 `~/.austere`。已有目录的权限保持不变。若向导提示目录可被他人写入，请先确认目录归属和共享需求，再收紧权限。

### 选择运行方式

源码需要 Python ≥ 3.12 和 [uv](https://docs.astral.sh/uv/)。在 Austere 仓库中安装依赖并运行：

```bash
uv sync
uv run austere
```

让 agent 操作另一个项目时，在**目标项目目录**运行，`--project` 指向 Austere 源码仓库：

```bash
cd /path/to/your/project
uv run --project /absolute/path/to/Austere austere
```

上面的路径需替换成实际目录。`uv sync` 只准备仓库环境，不会自动给所有 shell 安装全局 `austere`。
也可以先激活仓库虚拟环境，再从目标目录调用命令。

已下载 wheel 时，也可将 `uv tool install --python 3.12` 后接实际文件路径安装。以下限制适用于平台编译包。
wheel 文件名中的 Python ABI、操作系统和架构必须匹配；源码支持 Python ≥ 3.12 不代表
任意 wheel 都能在任意 Python 上安装。不要把 `<platform>` 等占位符作为真实文件名执行。

### 截图浏览器准备

此项可选，开始对话无需安装浏览器。

内置 `chrome-screenshot` 使用 Playwright 配套 Chromium，不要求系统安装 Google Chrome。
普通 `uv sync` 已包含 Playwright Python 包，但不会下载浏览器或安装系统库。
首次使用时，agent 会检查匹配浏览器；缺失则只请求批准下载，随后尝试截图。
Linux 系统依赖不由 agent 安装：确认缺库时给出手动命令，等待你在自己的 Linux 终端执行，
确认完成后再继续原截图任务。环境已可用时，不会每次要求安装系统包。

在 Linux 上，也可在 Austere 源码仓库中提前下载浏览器。请以普通用户运行；
已有自定义缓存时，将路径替换为原有绝对路径：

```bash
PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" uv run python -m playwright install chromium --no-shell --no-remove
```

如果浏览器已下载，但启动时提示缺少 `libatk-1.0.so.0` 等系统库，无需重新下载。
在所用 Playwright 版本支持的 Linux 上，请在自己的终端手动执行以下命令。
它会调用系统包管理器，可能安装/更新依赖并需要管理员权限；按安装器提示在该终端处理密码，
不要在聊天或 Austere 输入框中提供密码：

```bash
PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" uv run python -m playwright install-deps chromium
```

完成后回复“装好了”，agent 会继续原截图并检查结果；只回复“允许安装”不会触发 agent 代执行。
即使环境支持免密 sudo，系统依赖仍由你手动安装。不支持或无法确认支持的发行版应先由用户/管理员准备受支持环境，
不盲目套用系统包命令。如果此前已有安装挂起，先确认旧进程退出，再执行新命令，避免并发安装。

检查、安装、手动依赖修复和截图的每条命令都要显式传入同一个持久绝对缓存路径，不能依赖上一条命令的 `export`。
不要使用执行器临时 `XDG_CACHE_HOME`：其内容会随 sandbox 命令结束被删除。
agent 下载浏览器时，写入沙箱外的用户缓存需要必要的单次宿主批准；`uv sync` 不会创建浏览器缓存。
macOS/Windows 的浏览器准备方式不变；默认缓存路径与完整权限规则见[浏览器检查契约](agent_reference.md#built-in-skills)。

发行包安装用户应将上述 `uv run python` 替换为 skill 加载结果中的 `Python interpreter` 实际路径，
不要安装到无关的系统 Python。

### 配置凭据

使用向导后可以跳过本节。以下方式适用于手动配置和自动化。

CLI 读取**启动工作目录**的 `.env`，文件中的同名值覆盖已有 shell 环境变量。
也可以在启动环境设置凭据；不要把真实 key 放进提交、日志或聊天。

```dotenv
DEEPSEEK_API_KEY=replace-with-your-key
```

这只是格式示例，需替换为自己的值。默认配置使用 DeepSeek；其他 provider 的凭据、base URL
和模型能力通过 [setting.json](setting_json/README.md) 配置。
检查 key 时只确认“已设置/未设置”，不打印内容、长度或脱敏片段。

SDK 的环境加载行为由 ClientConfig 控制，不应把 CLI 自动加载 cwd `.env` 的行为推定给所有嵌入方式。

### 最小设置与启动选项

`~/.austere/setting.json` 不存在时用内置默认；存在但格式错误会报错，不悄悄回退。
首次配置看[快速开始](setting_json/README.md#快速开始)；接入多个服务时可参考
[setting.example.json](setting_json/setting.example.json)，按实际服务修改提供方和模型。
不要把生成参数继续写进已废除的参数类环境变量。

常见启动选项如下；源码运行时把 `austere` 替换为 `uv run ... austere`。

| 选项 | 用途 |
|---|---|
| `--provider NAME --model NAME` | 覆盖本次启动模型选择；文件 provider 下可使用模型别名 |
| `--workspace PATHS` | 逗号分隔工作区；默认 cwd |
| `--prompt NAME`、`--list-prompts` | 选择或查看角色预设；列表无需启动模型会话 |
| `--tool-mode sandbox` | 显式要求 OS 写沙箱，无后端则失败 |
| `--mcp-config PATH` | 显式连接外部 MCP 服务 |
| `--resume [RUN_ID]` | 恢复指定或 latest 存档 |
| `--no-auto-plan` | 禁用 agent 自主进入规划，不禁用用户 `/plan` |
| `--no-auto-wake` | 不因后台完成自动唤醒；也不提供会话提醒工具 |
| `--no-memory` | 关闭记忆资源与相关指令 |
| `--run-store memory` | 临时会话，不用于跨进程恢复 |
| `--theme auto\|dark\|light` | 终端配色；默认 `auto` 读取 `COLORFGBG`，无法判断则用暗色，见[终端主题](setting_json/README.md#终端主题) |

完整开关以 `austere --help` 为准。配置优先级：显式参数 > model > provider defaults > 内置默认；
模型选择还受文件 `active` 控制。细节只在[配置参考](setting_json/README.md)维护。

## 日常交互

### 输入、历史与复制

stdin/stdout 均为 TTY 且 TERM 不是 dumb 时使用全屏终端；其他情况下使用文本输出。

- Enter 发送；Ctrl+J 换行。Shift+Enter 仅在主输入框、终端链路传递可区分编码且协商成功时换行。
  不支持时使用 Ctrl+J；不能仅凭终端名称断言支持，macOS Terminal 不承诺原生 Shift+Enter。
- PageUp/PageDown 翻页，Ctrl+Home 到首条，Ctrl+End 恢复跟随；滚轮可回看。
  上翻后新内容不抢阅读位置，发送新消息或回到底部可恢复跟随。
- 运行时可以排队输入；Esc 根据当前焦点取消选区/模态/面板、撤回排队输入或停止执行。
  空闲双 Esc 可进入回滚流程，不要把每次 Esc 都理解为强杀进程。
- 聊天区左键拖选、跨屏选择，释放后自动复制可见文字；不导出被隐藏或截断的内容。
  本机写系统剪贴板，SSH 发 OSC 52 请求，客户端不一定接受，`copy request sent` 不代表已复制。
- 终端原生选择修饰键仍可用。SSH/tmux/screen 的权限与嵌套链配置见
  [SSH 复制配置](tui_contract.md#ssh-复制配置)；Austere 不自动改终端配置。

`/help` 是当前键位与命令入口。真实终端/平台验证范围见 [TUI 契约](tui_contract.md)，
模拟编码或 PTY 测试通过不等于物理按键与客户端剪贴板已验收。

### 图片与输出详情

`/attach <path>` 为下一条输入附图；Alt+V 或终端能传递的 Ctrl+V 可从系统剪贴板读取图片。
Windows Terminal 可能自行消费 Ctrl+V，Alt+V 是另一入口。支持 PNG/JPEG/GIF/WebP，单图上限 10 MiB。

剪贴板图以 `[image #N]` 占位绑定本次提交，删掉占位即丢弃；未成功发送的附件不会悄悄流入下一条消息。
目标模型必须支持图片。工具 read_file 的图片输入要求模型显式 `vision=true`，否则只返回元数据。

长输出的聊天摘要不是完整日志。按当前界面的详情提示（Ctrl+O）查看；模型也可用工具返回的资源引用续读。
详情不可用或输出保存失败会明确提示，不把截断预览当作完整结果。

### 常用命令

| 命令 | 用途 |
|---|---|
| `/help` | 命令和快捷键 |
| `/exit`、`/quit` | 退出；恢复提示在终端还原后显示 |
| `/clear` | 新 run、清空当前展示；不等于删除历史存档 |
| `/messages`、`/stats`、`/summary` | 查看历史条目、统计和最近摘要 |
| `/tools` | 当前实际列出的工具 |
| `/attach <path>` | 为下一条消息附图 |
| `/skill [list\|reload\|<name> [task]]` | 发现、刷新或加载技能 |
| `/model` | 切换本进程模型与强度 |
| `/effort [value]` | 只调整当前模型的推理强度 |
| `/plan <task>`、`@planner <task>` | 开始规划任务 |
| `/plan` | 显式退出规划，不代表批准实施 |
| `/approval` | 切换审批模式 |
| `/compact` | 立即摘要压缩，无参数；不再支持 `/compact force` |
| `/save`、`/runs` | 显式保存、列出存档 |
| `/resume [id\|latest]` | 继续可恢复执行，或加载存档 |
| `/checkpoints` | 查看当前 run 的回滚点 |
| `/rollback [id\|--last-turn] [--force]` | 预览并回退；force 可覆盖文件冲突，应慎用 |
| `/delete-run <id>` | 删除指定存档，不是停止当前执行 |
| `/prune-runs --done` | 清理已完成 run；普通等待输入不等于 done |

删除/清理存档是独立操作；如只想重新开始对话，使用 `/clear`。

<a id="model-switching"></a>
## 模型与推理强度

settings 启动时读取一次；`/model` 可以在已加载、启用的候选之间切换，不联网发现模型，也不重新读文件。
`/model` 依次选择模型、强度并确认；取消保持原设置。

```text
/effort                 打开当前模型的强度菜单
/effort high            选择命名项或原生 high
/effort xhigh           在允许原生 effort 时输入菜单外值
/effort default         恢复当前模型的配置默认值
```

- `/effort` 不换 provider/model，不二次确认；自定义命名项精确匹配完整文字，例如
  `/effort Quick pass`，保留大小写/空格，不要额外套 shell 引号。
- default 不固定等于 medium。同设置不重建客户端；协议建议档位不保证远端支持。
  未知模型可有协议回退，DeepSeek 推荐 off/high/max；不会把 off/none/xhigh/max 自动互换。
- `reasoning_options={}`、明确禁用 reasoning 或预算型模型可能不接受原生输入；
  自定义选项与补丁见[配置参考](setting_json/README.md#自定义可选推理档位)。
- 切换保留对话、工具、审批、MCP、计划和后台任务；下一次主请求/压缩使用新模型。
  运行中的子代理不变，后续默认继承模型的子代理不继承主会话临时 effort。
- 选择仅本进程有效，clear/resume/rollback 不撤销，退出重启按启动配置。
  切换可能失去供应商提示缓存，不发收费探测，也不在远端失败后自动切回。
- 有用户图片且目标明确 vision=false 时拒绝。可接受摘要代替图片时，先 `/compact` 再重试；
  不会自动删图或压缩替你决定。

全屏中这两个命令使用临时面板，成功/未变更/取消只刷新状态栏，不写聊天回执；
输入历史仍可调出命令。错误、阻止原因和需要 `/resume` 的提示仍保留；非全屏输出精简文字结果。

### 参数拒绝后的恢复

通常只在完整回合间切换；活动执行、pending tools、等待恢复的中断会阻止切换。
若主模型或摘要在**任何 delta 前**因结构化请求参数错误被拒绝，且没有 pending tools，
可在同模型使用 `/effort high` 或 `/effort default`，再显式 `/resume`。
这不是放开 `/model`，也不会重放已完成工具。

资格只在当前进程/失败步骤有效，新轮、load、clear、rollback 会清除。
主模型已有部分输出后失败按原逻辑结束本轮，可调整后发新消息；摘要部分输出后失败仍保持暂停限制。
鉴权、限流、网络错误不会被误称 effort 拒绝；界面无法确认字段原因时会说明不确定。

## 计划与审批

### 计划的三个阶段

1. 输入 `/plan <task>` 或让 agent 提出计划。规划可调查、复现和验证，工具沿用普通权限。
2. agent 用命名计划文件起草；需要取舍时通过问答询问。计划不因普通澄清消息自动退出。
3. exit_plan_mode 触发审阅：可批准、批准并启用 auto_edits、反馈修订或返回用户。

草稿本身不授权实施；裸 `/plan` 退出也不表示批准。
在 auto 模式下 exit 会自动批准，不出现人审门；需要审阅计划时不要依赖 auto。
已批准计划保留为 `austere://plans/<name>.md`，可供 agent 在压缩后回读。

### 审批模式与沙箱

Shift+Tab（普通输入中）或 `/approval` 切换模式；模态内不绑定模式切换。

| 模式 | 需要审批的工具调用 |
|---|---|
| manual | 交给用户；已记忆的 bash 前缀可提前命中允许规则 |
| auto_edits | 一般文件读写可自动批准，命令由 LLM 审查，非 safe 或审查失败回人工 |
| auto | 自动批准，包括普通 DANGEROUS 调用；明确拒绝规则仍有效 |

只读/SAFE 工具并非都先进入审批；区外访问与 Git metadata 写入会升级风险。
用户问题仍需回答，不因 auto 自动选择。安全 reviewer 是便利过滤器，不是安全证明。

Linux/macOS CLI 默认优先写沙箱，无后端会提示后用 host；显式 `--tool-mode sandbox` 无后端失败。
Windows CLI、SDK/headless 默认 host。沙箱允许工作区及临时目录写入，**不隔离网络，也不限制所有读取**。
Git metadata 在支持的后端/布局中只读；提交等操作需要经批准的单次 host escape 或 host 模式。

`sandbox=false` 是针对确有必要操作的新 DANGEROUS 调用，不是框架偷偷绕过失败。
需要审慎审查真实命令和目标，不把“只读”“沙箱”或“模型认为 safe”当作秘密不会外发的保证。

## 停止、恢复与回滚

### 区分四种操作

| 操作 | 保留与影响 |
|---|---|
| 停止当前轮 | 尽量保存 partial 与工具状态；不自动撤销副作用或杀死独立后台任务 |
| `/resume` | 继续可执行的未完成节点；正常 waiting 会话应直接发送新消息 |
| `/compact` | 用摘要替代后续请求中的旧历史投影，原历史、审计和回滚信息不删除 |
| `/rollback` | 回到 checkpoint，可选择只改对话或同时恢复受追踪的工作区文件 |

默认 SQLite 存在 `~/.austere/`，`/save` 显式保存，普通节点另有自动恢复投影。
命令行 `--resume` 默认 latest；workspace 匹配不到而回退全局 latest 时有提示，注意确认目标。
`--run-store memory` 不能拿来期待跨进程恢复。

### 压缩与预算

当前 `/compact` 是摘要压缩，不再先淘汰工具输出，也没有 force 参数。
自动触发同时考虑配置阈值和至少 40k 的摘要余量；正的有效窗口 ≤40k 会被拒绝。
`token_budget <= 0` 关闭自动触发，不代表供应商窗口无限大。
压缩失败保留原历史，不能靠无限重试或缩小预算假装解决 provider 超限。

### 回滚限制

精确文件恢复只覆盖第一方 write_file/update_file 记录的**工作区**修改。
shell、脚本、Git、网络请求、区外写入或外部 MCP 的副作用不保证可逆。
回滚预览会说明未知副作用；文件与记录的修改后内容不一致时默认拒绝，`--force` 会覆盖冲突。

回滚后的草稿可恢复被丢弃轮的输入，但附件不会自动恢复。
崩溃时已开始而无可靠结果的工具调用会标记未知，不自动重试；先确认现实状态。

## 后台工作

### shell 与 explore

需要持续运行的服务/观察任务可通过后台执行返回 task id；结束时通常自动通知，不必反复查询等待完成。
输出工具可以读增量日志，也可做一次有上限的 wait。停止当前对话轮不等于终止这些任务。

explore 是只读事实子代理，不负责最终审查裁决、诊断或设计选择；主 agent 汇总并核验关键证据。
TTY CLI 可后台运行；piped/headless/公共 SDK 默认同步，避免会话关闭时只拿到启动确认。
完成答案可保存到 `austere://subagent/<id>.md`，但任务本身不跨进程恢复。

状态栏非空 shell/subagent 组可进入详情。输入无草稿时从最新历史位置向下选择任务组，
Enter 打开；面板 x 连按两次终止所选任务，Esc 逐层退出。查看面板不消费模型通知。
用户 kill 另通知模型；已完成任务不会被误标成用户杀死。

`--no-auto-wake` 不自动开始空闲跟进，正常输入或工具批次边界仍投递已有完成通知。
`/clear` 会切换到新 run、取消提醒并清理旧 run 的子代理，**不会终止后台 shell**。
仍在运行的 shell 任务归属于旧 run，新 run 的 output/kill 工具会因归属不符而拒绝操作；
需要停止这些任务时，应在 `/clear` 前显式使用 `bash_kill` / `shell_kill` 或任务面板终止。
正常退出进程会执行后台资源清理，但强制终止或崩溃不保证完成清理。
恢复时可能收到丢失任务说明，不能把它当作任务仍在运行或已经终止的证明。

### 会话提醒

可请 agent 稍后提醒或有限次跟进。只有交互 TTY 且 auto-wake 开启才提供 reminder 工具；
这不是持久定时服务，也不会授权后续命令。

- 默认一次，重复必须有有限次数；忙时最多一条待投递，不补发所有错过周期。
- 提示中的 scheduled_due_at 与 delivered_at 分别表示原定与实际入历史时间，is_final 表示不会再来。
  到期不保证精确时间执行后续工作。
- stop 保留提醒；退出、clear、加载会话或 rollback 取消计时。
  恢复只报告旧提醒失效，不自动重建；不需要时应明确取消。

## 扩展与 SDK

- 角色：`--list-prompts` 查看有效预设；`--prompt security` / `intelligence` 选择随包角色，
  `--prompt react` 回默认。自定义主 persona 不能改变实际工具权限，配置见[角色设置](setting_json/README.md)。
- Skills：项目覆盖全局再覆盖内置；正文按需加载。`/skill reload` 刷新发现。
  内置 [Humanizer](../austere/core/skills/builtin/humanizer/SKILL.md) 支持中文、英文和中英混排润色，默认保留原文语言。
  例如 `/skill humanizer 润色下面的中文，保留作者语气：……`，
  或 `/skill humanizer Polish this paragraph without changing its meaning: ...`。
  只需建议时明确说明“仅审阅，不修改文件”；新增技能后执行 `/skill reload`，用 `/skill list` 确认已发现。
  研究图契约见[研究图](research_graph.md)，浏览器截图技能的可选依赖不随普通安装自动拉取。
- MCP：仅 `--mcp-config` 显式连接，配置示例见 [MCP 配置](../config/README.md)。
  外部工具不自动获得第一方预览、精确回滚或资源解析能力。
- Memory：跨会话 Markdown 记忆默认开启，只有明确要求才写；可用 `--no-memory` 关闭。
- Python 嵌入：使用 `austere.ClientConfig`，传给 `austere.ask(..., config=...)` 或 `austere.Client(config)`。
  完整独立脚本见 [SDK 示例](sdk_examples.md)，状态、超时、审批和流契约见 [SDK API](agent_reference.md#sdk-api)。
  SDK 默认无人审批即拒绝；必须显式设计回调、工具筛选或批准策略，不要照抄旧扁平参数示例。

## 常见问题

| 现象 | 先检查什么 |
|---|---|
| `austere` 找不到 | 是否只做了源码 uv sync？用 uv run --project 指定仓库或激活其虚拟环境 |
| 配了 key 仍提示缺失/错误服务 | 当前 cwd 的 .env、provider 别名和 api_key_env；只检查是否存在，不打印值 |
| 安装时下载失败 | 检查 Release 附件、uv、Python 和包索引的网络访问。校验失败时停止安装，重新从可信来源下载 |
| 启动时报 tokenizer 错误 | 首次加载分词表需要访问 `openaipublic.blob.core.windows.net`，并需要可写的本地缓存 |
| Model endpoint redirected the request | 核实服务商的最终 API 根地址，按[连接与鉴权](setting_json/README.md#连接与鉴权)更新设置 |
| Authentication failed 或 Access denied | 确认站点、账号及模型权限，用 `austere init` 重新配置 |
| Model or endpoint not found | 核对模型 ID 和服务根地址，确认没有填入具体的请求路径 |
| 改 setting.json 没生效 | 设置启动时读一次，重启加载；/model 只选已加载候选 |
| SDK 报意外关键字 workspace/provider | 改用 ClientConfig；对照当前 SDK 示例而非版本快照 |
| `/compact force` 报用法错误 | 当前只接受无参 /compact |
| Git 提交/配置写入权限错误 | 当前是否 sandbox？Git metadata 受保护；不要按错误文本盲目 sudo/chown |
| 输出提示权限错误却是写 home 配置 | 优先每命令重定向可写位置，确需 host 再申请明确 escape |
| Shift+Enter 发送而非换行 | 用 Ctrl+J；检查完整终端/tmux/SSH 链路，不根据外层名称推定支持 |
| SSH 复制只显示 request sent | 客户端是否允许 OSC 52、复用器链是否配置、选区是否过大 |
| 停止后还有后台任务/提醒 | stop 只中断当前轮；显式 kill/cancel 或退出清理 |
| 恢复后不自动继续 | 可能是正常等待输入；直接发送新消息。未知已开始工具不会盲重放 |
| 出现 `warning …` 单行提示 | 终端只显示首行；完整记录（含 traceback）在 `~/.austere/logs/austere.log`（随 `--run-store-path`），MCP stdio 服务器的 stderr 在同目录 `mcp.log`。启动时提示 log file unavailable 则日志未落盘，`warning` 会在终端显示完整内容 |

报告问题时附命令、版本、平台、复现步骤和脱敏后的错误类别；不要附凭据或完整环境变量。

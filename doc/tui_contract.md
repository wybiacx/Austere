# TUI 契约

`austere/tui/` 的**现状**：分层与依赖方向、token 层的三个单一来源、i18n 契约，
以及 14 条设计不变量各自由什么守住。

正文描述当前契约；文末裁决表保留决定及其替代关系，不能把被后续裁决替代的句子当成现状。
源码与测试引用的不变量编号和 `D<n>` 保持稳定，迁移过程留在 git history。

## 按修改区域阅读

| 修改区域 | 对应章节 |
|---|---|
| 依赖、token 或文案 | [分层](#分层与依赖方向)、[token](#token-层三个平级的单一来源)、[i18n](#i18n-契约) |
| 输入与会话 | [键盘协议](#主输入框的-shiftenter-与键盘协议)、[全屏与历史](#全屏会话与历史视口)、[SSH 复制](#ssh-复制配置) |
| 输出、后台与审批 | [动态历史与详情](#动态工具历史末尾状态与详情)、[后台面板](#后台任务面板)、[渲染约定](#渲染约定) |
| 验证与取舍 | [不变量](#14-条设计不变量各由什么守住)、[验收](#验收改-tui-之后跑什么)、[裁决表](#附录裁决表) |

用户操作见[当前指南](user_guide.md)；session 与事件 payload 只在[前端接入](frontend_integration.md)维护，
后台通知/取消/恢复只在[运行时参考](agent_reference.md#background-work)维护。

## 分层与依赖方向

依赖严格自上而下，同层之间可以互相 import 但不得成环。
对外只 import `austere.app`；需要的 core 名称经 `app/frontend.py` 转出，见[分层](v2_architecture.md#layers)。

```text
austere/tui/
│
├── theme.py              ① token：颜色、字形、分隔符、省略号
├── keys.py               ① token：键位名的写法与对应的 prompt_toolkit 绑定
├── messages/             ① 文案目录：用户可见字符串（en/ 默认、zh_CN/ 部分翻译）
│         ↓
├── layout/               ② 布局原语与 locale 敏感的格式化器
├── markdown/             ② markdown 渲染族：document / wrap / stream
│         ↓
├── blocks/               ③ 块语法原语：result / clamp / diff / lang
├── tools/                ③ 工具块语法：base / registry / renderers/<域>
├── screens/              ③ 静态屏与回放条目：banner / listings / replay / notices
│         ↓
├── stream/               ④ 事件 → 块的编排
├── transcript/           ④ 展示源、离屏渲染、分块布局与流式尾部
│         ↓
├── live/                 ⑤ live region 渲染
├── controls/             ⑤ prompt_toolkit 控件
├── clipboard.py          ⑤ 剪贴板读取
│         ↓
├── menu_header.py        ⑤ 选单瞬态 header 的捕获与「装不装得下」的唯一判定
│         ↓
├── approval.py           ⑥ 审批面板、选单分支与决策记录
├── rollback.py           ⑥ /rollback 范围选单：预览作为瞬态 header
├── session.py            ⑥ 终端接管、输出路由与展示替换
└── adapter.py            ⑥ TerminalAdapter：协议实现与 turn 生命周期编排
```

### `console.py` 与 `display.py` 是跨层服务，不在编号里

两者是**单例服务**而不是某一层的成员：`get_console()` 是主展示 Rich Console（离屏布局另建不提交内容的 console），
`get_display()` 是流式状态协调器。`screens/`、`stream/`、`live/`、`menu_header.py`、
`approval.py`、`rollback.py`、`adapter.py` 都直接消费它们——按编号排会把箭头画反，
所以它们不参与编号。

真正的边界是另一条，而且更强：

> **`blocks/`、`layout/`、`markdown/`、`messages/`、`tools/` 是纯 renderable
> 生产者——给输入、返回可渲染对象，不自己往终端打，也不问「现在有没有 live
> region」。它们对 `console` / `display` 零依赖。**

由 `test_pure_renderable_packages_do_not_import_the_console_services` 守住。
它保证这些包可以被单测直接调用、被非终端前端复用，也保证块始终是**值**。

`controls/` 今天同样零依赖，但它是 prompt_toolkit 那一侧、将来未必，未纳入断言。

### 文件粒度

判据是**一个文件应当只有一个被读取的理由**：改 bash 审批面板的人（或 coding
agent）应该只读那一个文件，而不是把整个 renderer 注册表连同 diff 算法一起载入。
800 行是这条判据的下游指标，不是目的——一个 300 行但混着三个关注点的文件同样要拆。

文件粒度由代码评审判断，不再用 pytest 维护逐文件行数上限与豁免表。
`adapter.py` 是多协议门面；是否拆分应取决于职责与维护成本，而不是新增几行便触发测试。

## token 层：三个平级的单一来源

三者性质相同——渲染期按 key 取值、进程启动即确定、运行期不变——所以平级而不是
从属。分成三个而不是一个，是因为它们各自解析的东西不同，混在一起会让「换主题」
「改键位」「换语言」耦合成一件事。

| 模块 | 拥有什么 | 守卫 |
|---|---|---|
| `theme.py` | `PALETTE`（颜色）、`GLYPHS`（字形/分隔符/省略号）、Rich 主题 | 代码评审与外观快照检查，不锁定色值、字形同值组及字面量位置 |
| `keys.py` | `KEY_NAMES`（写法）+ `KEY_BINDINGS`（按键序列）、`KEY_ALTERNATIVE_SEP`、`digit_range()` | `test_keys.py` 检查表的键集合一致；结构测试检查提示与真实绑定 |
| `messages/` | 每个 locale 一个包：`catalog.py` 整句条目 + `wordforms.py` 词形数据 | 见下节 |

`controls/style.py`（prompt_toolkit 样式表）**由 `PALETTE` 派生**，不并列手写；
两套样式表的命名与取色一致性由代码评审维护。

键位名的排版约定（D34 修订 D22）：全小写、`+` 连接修饰键、裸箭头对——`esc` / `enter` /
`ctrl+j` / `shift+tab` / `alt+v` / `↑↓` / `←→`。目录条目只写占位符（`{esc}`），
由 `messages.hint()` 注入。

## i18n 契约

范围：**只有 `austere/tui/` 的终端展示字符串**。`austere/core/` 与 `austere/app/`
的工具描述、prompt、错误消息属于模型上下文或运行时协议，不在其中。

### 目录形状

```text
messages/
├── __init__.py     locale 解析 + 访问器：text() / hint() / plural_forms() / tense_forms()
├── en/             默认 locale：catalog.py（整句条目）+ wordforms.py（PLURALS / TENSES / plural_category）
└── zh_CN/          部分翻译：只有 catalog.py
```

承载形式是**模块内常量表**（D11），不用 JSON 资源或 gettext：本仓发 Cython
wheel，JSON 要走 package-data、gettext 要编 `.mo`，两者都与既有构建链路相冲。
加一个 locale 就是加一个子包，`packages.find` 自动收录，不需要改打包配置。

### 访问与回退

- `messages.text(key, /, *, locale=None, **params)` —— `key` 是**仅位置**形参
  （否则 `{key}` 占位符会撞名）。
- 缺 key：先在当前 locale 找，再回退默认 locale；两级都没有就把 key 本身上屏
  （可见但不崩）。
- 缺参：占位符原样保留（含格式说明符，`{rate:.0%}` 保持 `{rate:.0%}`），不炸掉
  整块渲染。
- `zh-CN` 只翻了一半是**正常状态**：未翻的键逐 key 回退英文，缺席的整张词形表
  回退默认 locale 的复数规则。

### 值与规则的分工

> 目录存**值**（可被翻译替换的字符串），`layout/` 存**规则**（把数字、时长、
> 宽度变成字符串的算法）。

`format_duration`、截断、计数短语三者都需要按 locale 分支，但分支逻辑是代码不是
资源——把算法塞进资源文件，翻译者就得写代码。目录只提供规则所需的词形数据。

**一处有意的例外**：`plural_category(n)` 住在 locale 模块里。一个名词在 n=2 时
用哪一栏是语言语法而不是排版取舍，gettext 的 `Plural-Forms:` 头同样把它交给
翻译者。数据形状与 CLDR 兼容（`{"one": …, "other": …}`），将来加俄语只需该
locale 补 `few`/`many` 并换自己的规则函数，**调用点一行不动**（D14）。

### 刻意不进目录的字符串

| 什么 | 为什么 |
|---|---|
| 工具显示名（`Read` / `Bash` / `GitLog`，`layout/naming.py`）| 标识符的展示形式，不是句子。同一批名字喂审批标题、安全审查与审计记录，翻译会让审计记录随 locale 变（D13） |
| 模型侧串（`user question canceled`、wizard 答案文本的 `custom: ` / `; `）| 拼进工具结果喂模型并被持久化，同上（D24） |
| 历史条目的种类名与角色名（`user` / `assistant` / `tool` / …）| 与数据里的 `item.role` 同词汇 |
| 键位名 | 住 `keys.py`，目录里只有占位符（D22） |
| `/help` 左列的命令写法 | 标识符，同工具显示名 |

这些例外按上表在代码评审中判断，不再维护自然语言字面量扫描器及豁免名单。

### locale 的来源：已裁决，未接线

D12 定为 `~/.austere/setting.json` 的运行期 knob（不开 `LANG` 探测、不加 CLI
flag）。**目前没有接线**：`resolve_locale(None)` 恒返回默认 `en`，`zh-CN` 只能
由 `locale=` 实参选中。接线要改 `app/config.py` 与 `cli.py`。

接线时要知道的两件事：`zh-CN` 有守卫保证它不腐坏，但**没有任何测试或快照证明它
在真实会话里好用**（中文比英文宽，wizard 的图例与进度行右对齐都可能撞线）；
千位分隔恒用 `,`，`count_phrase(grouped=True)` 是第一个要回访的点。

## 主输入框的 Shift+Enter 与键盘协议

- Enter 发送，Ctrl+J 换行回退，`Buffer(multiline=False)` 不变。Shift+Enter
  仅在主输入框编辑时换行；草稿、附件及队列不被提交或清空，任务标签、任务面板、
  模态继续拥有原有 Enter 语义。`keys.py` 统一管理快捷键 token。
- 回合运行中 Enter 把输入排进预输入队列，唯一例外是 `/steer <text>`（参数可在任意空白之后，
  含换行）：它直接交给 `AgentSession.accept_steer`，接收后在队列区以 steer 标记显示，直到
  `user_steered` 事件到达；回合已关闭时以 `/steer <text>` 原样排队并提示，由 REPL 作为普通
  消息发送；带附件时拒绝并保留草稿。
  回合结束退回的 steer 以 `/steer ` 前缀放回当前草稿之前。语义见 [steer](agent_reference.md#steer)。
- `controls/input_terminal.py` 在当前 Application 的备用屏幕进入/退出边界管理
  Kitty 协商；仅真实 VT TTY 输入/输出且非 `TERM=dumb` 时发起。先发 `CSI ? u`
  和 DA1 查询，以有序 DA1 响应作为查询批次边界；有能力响应（包括 flags=0）才
  push flag 1，随后再次查询确认。整个协商预算 250ms，首屏及输入不等待协商；
  不支持、无响应或确认失败时回退，确认失败撤销本次 push。
- 只启用消歧义 flag 1，不开启按键释放、全键上报等增强，不叠加 modifyOtherKeys，
  不以终端名称作能力白名单，也不修改用户终端配置。退出备用屏幕前只 pop 本应用
  实际 push 的一次状态，主屏幕及备用屏幕的独立键盘栈不混用。暂停/恢复重新协商；
  正常退出、取消、异常（含首次渲染失败）均清理模式、计时器和实例挂钩。
- `controls/input_compat.py` 在现有输入实例上分帧，`input_keyboard.py` 将 CSI-u、
  xterm 修改键编码映射到现有按键模型。Shift+Enter 使用独立标记且 data 为普通
  回车；Esc、Ctrl、Alt、功能键和数字键盘保留可表达的现有语义。未知扩展键安全
  消费；不修改全局 ANSI_SEQUENCES/前缀缓存，不新增读取者，不读取系统 Shift。
  Kitty 的 Shift 文本转换优先使用显式 shifted-key；flag 1 未提供该字段时，
  ASCII 标点采用美式布局回退，不能据此保证所有键盘布局。xterm 已转换的字符
  和数字键盘字符不再次套用该映射；Alt+Shift+逗号/句号保留历史首尾跳转语义。
- 查询响应（含迟到响应）不交给 KeyProcessor，协议前缀跨 Escape flush 隔离，
  有 128 字符上限和 250ms 前缀期限；过期响应尾部消费到终止字符。普通 VT 序列
  仍交原解析器处理，保留 Escape 超时。括号粘贴正文完全绕过协议解码，Windows
  原生输入仍从原事件保留 Shift，合批粘贴不得含合成序列。
- `/help` 说明自动探测与 Ctrl+J 回退。无法传输不同编码的终端无法识别 Shift；
  macOS Terminal 不承诺原生 Shift+Enter。tmux/SSH 根据最终输入链路实测，不能
  根据外层终端或设置 SSH 环境变量就声称支持；不使用透传绕过中间层。
- 协议依据：[Kitty keyboard protocol](https://sw.kovidgoyal.net/kitty/keyboard-protocol/)。
  自动测试分别覆盖解析、真实 KeyProcessor 分派、Application 生命周期及 PTY
  模拟终端响应；这些均不能代替真实终端按键验证。实测入口为
  `uv run python -m tests.playground.keyboard_probe --output /tmp/austere-keyboard.json`，
  直接在目标终端运行且不重定向 stdout。输入 A、Shift+Enter、B、Ctrl+J、C、Enter，
  支持时应收到单条 `A\nB\nC`；再用 `/quit` 正常退出或 `/crash` 检查异常恢复。
  报告记录测试输入、协商输出与提交内容，只应输入可公开的测试文本。

当前验证边界（2026-10-04）：本机安装 iTerm2 3.6.10、Terminal 2.15、tmux 3.5a；
GUI 工具拒绝访问两个终端，故终端实际按键编码及物理按键实测均**未验证**。
隔离的 tmux 3.5a 会话已验证：只返回 DA1，没有 Kitty 响应，未启用扩展模式，
Ctrl+J 回退正常；输入由 tmux send-keys 注入，不代表外层终端物理按键验证。
SSH 实际链路和 Windows 原生实测亦未验证；Windows 平台专属测试在 macOS 跳过。
若 Terminal 中 Shift+Enter 与 Enter 均为回车，应使用 Ctrl+J；不得把注入编码测试
写成原生 Shift+Enter 已支持。

## 全屏会话与历史视口

交互入口要求 stdin、stdout 均为 TTY，且 `TERM` 不是 `dumb`；否则使用普通文本输出。
TTY 只有一个全屏 prompt_toolkit Application，聊天、输入、执行状态、审批与问答都在
备用屏幕中。`PageUp/PageDown` 翻页，`Ctrl+Home/Ctrl+End` 到首条/恢复跟随，滚轮
滚动聊天。上翻后新内容只产生提示，不抢阅读位置；输入草稿和附件不受滚动影响。
聊天历史支持左键拖选、边缘自动滚动及跨屏选择，松开后自动复制：本机会话写本机剪贴板，
SSH 会话通过 OSC 52 请求写客户端剪贴板；单击或空选区不复制。输入框、模态预览与展开的
后台任务面板保持原行为。终端原生选择修饰键仍可使用。

- 复制正文保留逻辑原文换行、代码缩进与空行，拼回宽度导致的软折行及被折行吞掉的
  词间空白；不导出原始 Markdown，不展开隐藏／截断内容，不跨表格列猜测拼接。
- 拖选依据最后实际绘制完成帧的位置和块版本，不使用最新数据源重新计算鼠标命中；
  布局测量和待绘制的滚动不能提前推进选区。展示修订只保留帧间变更的旧版本，开始
  拖选时才建立历史引用快照，不在每帧复制全部历史。拖选不暂停模型／工具；松开恢复
  实时展示并停在阅读位置。尺寸变化、模态、提交、clear／resume／rollback／重试删除
  及退出取消选区；Esc 优先取消拖选。
- 鼠标捕获覆盖终端内的移动／释放，终端外释放不可保证收到；返回后无按钮移动或 Esc
  取消。边缘定时器在结束、边界及取消时停止，不新增输入读取者。
- 逻辑文本提取（含整块布局与来源映射）在串行工作线程中完成，前台与后台使用各自的
  renderable 副本，发布源保持不变。取消通过线程信号在有界批次检查，并等待实际提取
  工作收尾，不能仅取消 asyncio 包装任务。结果返回后再次检查历史失效代数。
- 复制按松开顺序串行，本机 macOS／Windows／WSL／Wayland／X11 的系统工具写入在
  工作线程执行。SSH 通过主 Application 的原始输出发送 OSC 52，文本只进入 Base64
  载荷，不经过聊天输出路由，不进入运行历史。只在 Application 仍活动且未退出时发送，
  同一次 `write_raw` / `flush` 中不让渲染插入；这是有大小上限的同步终端输出，仍受
  SSH/TTY 背压影响。成功／发送状态短暂提示，失败明确通知，不泄露选区或编码内容。
  关闭时丢弃未开始任务，取消并收尾在途提取，等待带超时的在途系统写入结束，防止迟到复制。

- `AustereConsole.print` 是展示提交入口：有 `transcript` 时保存可重新布局的打印操作，
  没有时继续 Rich 文本输出。`capture()` 是离屏操作，绝不提交聊天内容。
- `transcript/model.py` 保存会话内展示源；`viewport.py` 以块 ID 和行偏移定位，只布局
  视口附近及当前变化块。布局缓存有界，淘汰缓存不删除源内容；内存仍随会话长度增长。
- `DisplayManager` 在全屏中保留稳定 Markdown 块并更新未稳定尾部，结束不再追加副本。
  失败重试撤回该尝试的块，不删除其间独立通知；文本模式继续保留不可撤回的打印提示。
- `controls/frame.py` 是停靠交互面板唯一的边框原语（D47）：圆角框，顶边承载标题，
  底边承载图例（右）与可选状态说明（左）；图例按条目降级并始终保留最后一条（Esc）。
  终端窄于 40 列或矮于 10 行时自动退为只有标题线的 `title` 模式，矮于 4 行时整体让位。
  图例条目由 `messages.hint_item` 按条目模板开头的占位符拆成「键名 + 说明」。transcript 不加框。
- `controls/modal.py` 承载模态控件和结果 Future，不停止主应用，也不创建第二个输入读取者。
  普通模态默认停靠底部；计划审批全屏；文件写入及 Bash/Shell 审批按实际内容高度自适应，最多占满可用屏幕，resize 重新测量。
  审批预览独立滚动，选项有自己的区域，小屏下跟随选中项；后台面板高度受限时跟随所选任务。
- `session.py` 拥有启动通知、stdout/stderr 与已绑定日志 handler 的路由和恢复。
  `ReplUI.replace_transcript` 用现有 `ReplayView` 原子替换恢复/回滚历史，纯清空用 None。
  `/clear` 成功后通过可选的 `reset_conversation(SessionStatus)` 恢复启动首页，横幅使用当前
  模型／推理设置；清空草稿、排队输入及附件，复位临时交互状态，不重启 Application。
  普通成功回执不留在首页，实际通知仍显示；非 TTY 保持文字回执。持久输入历史与配置不变。
  退出提示使用 `ResumeHintView`，在终端恢复后才打印，聊天记录不重新转储到 scrollback。
- `/model` 与 `/effort` 使用同一停靠式选择面板，模型、当前档位和操作说明只在瞬态 header
  中展示，关闭后不写入聊天。全屏中的两个命令不回显，成功／未变更／取消只刷新状态栏，
  不追加回执或空行；输入历史仍可调用命令。错误、阻止调整的原因、清理异常和显式
  `/resume` 的下一步提示仍保留。`/model` 保留最终确认；`/effort` 直接应用。
  非全屏路径保留精简文字说明和回执。此规则不影响其他命令，也不删除已有展示内容。
- 展示模型不是运行历史，不进入快照、journal 或模型上下文；渲染不消费后台通知。

### SSH 复制配置

`SSH_CONNECTION`、`SSH_CLIENT`、`SSH_TTY` 任一非空即走远端复制，不调用远端机器的
`pbcopy`、PowerShell、`wl-copy` 或 `xclip`。这里只处理文本复制，不改动粘贴、附件或图片。
OSC 52 是写请求，不读取剪贴板，也没有通用的成功回执：界面显示 `copy request sent`
只表示已发送，终端或复用器仍可能因权限、版本或自身大小上限而忽略请求。

客户端必须支持并允许 OSC 52 剪贴板写入。iTerm2 可检查
“Applications in terminal may access clipboard”；Ghostty、WezTerm、Kitty、Windows Terminal
与 VS Code 集成终端应按所用版本确认 OSC 52 支持及权限。macOS 自带 Terminal 不承诺
原生可用；不支持时换用支持 OSC 52 的终端或使用终端原生选区（修饰键由终端决定）。
远端的 TERM 不足以可靠识别本地客户端，不通过剪贴板读取或额外输入读取者探测能力。

仅 SSH 复制读取环境变量 `AUSTERE_OSC52`，不写入持久设置：

| 值 | 行为 |
| --- | --- |
| 未设置或 `auto` | 普通终端直接发送；`TMUX` 或 `TERM=tmux*` 指示 tmux 时封装；否则 `STY` 或 `TERM=screen*` 指示 screen 时封装。tmux 与 screen 指示冲突时要求显式配置。 |
| `off` | 禁止远端复制请求，提示使用终端原生选区。 |
| `direct` | 原始 OSC 52，不添加复用器封装。也适用于已配置原生 OSC 52 转发的 tmux。 |
| `tmux` / `screen` | 明确指定单层封装。 |
| `tmux,tmux` / `screen,screen` | 指定双层同类复用器。 |
| `tmux,screen` | Austere → 内层 tmux → 外层 screen → 客户端。反向嵌套用 `screen,tmux`。 |

显式链按**从应用向客户端、由内到外**列出每层，包括位于本地 SSH 客户端之外的复用器。
自动模式不能发现跨 SSH 隐藏的外层链；嵌套时应显式配置，例如在远端启动：

```bash
AUSTERE_OSC52=tmux,screen uv run python -m austere
```

- tmux 封装走 DCS passthrough。需要允许该能力的版本与配置；tmux 3.3+ 可在对应实例
  配置中使用 `set -g allow-passthrough on`（仅可见 pane）。每个被穿透的 tmux 都要允许。
- 若选择 `direct` 并依赖 tmux 原生转发，各层需要 `set -s set-clipboard on`，并确保
  外侧终端的 `Ms`/clipboard 能力配置正确；默认 `external` 不接受应用的剪贴板请求。
- screen 使用分段 DCS passthrough，每段含封装不超过 256 字节，并处理嵌套终止符。
  旧版 screen 还可能因合成的 TERM 太长而无法启动嵌套；这是会话配置问题，应使用与
  外层兼容的短终端类型（例如 `screen`）。不要为了复制重启或关闭已有工作会话。
- 允许 OSC 52 / passthrough 意味着终端内程序可以请求改写剪贴板；Austere 只在用户
  拖选释放后发送，不自动更改这些权限。
- 原文 UTF-8 上限为 64 KiB，完整封装上限为 128 KiB。超限整体拒绝，提示缩小选区；
  不截断、不拆成覆盖前次内容的多次 OSC 52。客户端仍可能有更低的限制。

协议与复用器测试见 `test_osc52.py`、`test_osc52_multiplexers.py`；复制队列及输出生命周期
由 `test_chat_copy.py`、`test_remote_copy_output.py`、`test_chat_selection.py` 覆盖。
`test_fullscreen_pty.py` 验证实际拖选产生的 OSC 52 不进入聊天记录、退出后不再发送。
真实复用器测试使用隔离配置/会话，验证外层 PTY 字节，**不等于**真实客户端系统剪贴板验收。
完整运行需安装 tmux 与 screen。测试按 tmux 版本生成配置：3.3+ 显式开启 `allow-passthrough`，
旧版省略这个尚不存在的选项；版本无法识别或读取失败时明确报错，而不猜测配置或跳过验证。
配置合法不等于功能通过：新旧版本都必须执行原有短/长文本、单层/嵌套链的完整字节断言，
不能仅凭版本号宣布兼容或不兼容。CI 显式安装这两个复用器，不能用缺失依赖的跳过结果替代完整验收；
真实客户端仍需手工验证系统剪贴板。

已定位的旧版限制：tmux 3.2a 的 `tty_block_maybe()` 会在待输出缓冲达到
`1 + 8 × 列数 × 行数` 字节时丢弃积压输出并重绘，DCS 透传也可能受影响；这不是输入缓冲的
1 MiB 上限。80×24 PTY 中，本测试约 72 KB 的 OSC52 序列会发生部分输出后被丢弃。
上游 3.3 的 `tty_cmd_rawstring()` 增加了 `TTY_NOBLOCK` 保护，避免透传积压进入该丢弃路径。
同环境对照中，上游 3.2a 与 Ubuntu `3.2a-4ubuntu0.2` 均为 10 项通过、4 项长负载失败，
上游 3.3 与 3.5a 的原有 14 项真实复用器用例全部通过。旧版失败应保留为实际能力暴露，
不通过放大测试终端、缩短负载或跳过来掩盖；可升级至包含该保护的 tmux，但仍需验证客户端行为。
源码依据：[3.2a tty.c](https://github.com/tmux/tmux/blob/3.2a/tty.c)、
[3.3 tty.c](https://github.com/tmux/tmux/blob/3.3/tty.c)。

## 后台任务面板

本节只维护前端交互；任务归属、输出读取、kill 通知与崩溃恢复见
[后台契约](agent_reference.md#background-work)。

- 状态栏仅显示非空 shell/subagent 组，数量只计运行中任务，先占宽度预算，再让上下文计量降级。
  `running_task_rows` / `rows_for_display` 是纯 peek，不推进 read_offset 或通知标记。
- 输入无草稿且位于最新历史时，向下进入首个 chip；已有 chip 焦点时不重新触发交接。
  chip 左右循环切换，Enter 打开组，向上/Esc 返回输入；不因一次向下把草稿的下一次 Enter 改成开面板。
  chip 聚焦且面板未开时，状态栏在 chip 后提示 `enter open`。
- 展开组在同一 Application 内取代输入区域，同时仅开一组（D48）。面板是 `controls/panel.py`
  的带框容器：顶边写组名与运行数，底边放图例（`esc close` 最后）及溢出说明；状态栏保留完整
  状态但不再承载图例，与 ModalHost 的隐藏状态栏规则无关。行内不重复工具名与 task id，
  选中行整行高亮，耗时（subagent 另有已开始的工具数）右对齐；subagent 的最近动作以 `⎿`
  挂在标签列下。主体最多占终端三分之一（至少 3 行），按任务块滚动，选中块始终完整可见。
  上下选行钳位不环绕，左右换组，Enter 打开所选任务的详情页，Esc 关闭面板。
- 详情页在同一面板内展示一个任务：标题写标签与状态（运行中带耗时，shell 结束写 `exit N`，
  已被移出注册表写 `ended`；x 待确认时确认提示排在状态之前，标题过长先截标签再从尾部截细节，
  确认提示不被挤掉），固定表头列出命令或 brief（最多 3 行）与 task id，下方滚动区
  显示 shell 日志末尾（经与工具尾巴相同的 ANSI 解码与裁剪）或 subagent 最近几条动作，
  始终停在最新一行；高度最多占终端一半。上下与数字键在详情页无效，左右换组时退出详情，
  `x` 只作用于该任务且仅在其仍运行时。Esc 逐层撤销：确认 → 详情 → 面板 → chip；Enter 在
  详情页同样返回列表。任务（乃至整个分组）在查看期间结束时，详情页保留最后一次快照，
  离开详情时若分组已空则一并关闭面板。
- x 两次确认以 task_id 而非行号绑定；移动、换组、Esc 或两秒过期撤销。
  动态列表变化时重新校准焦点、选择与 armed kill，不能杀掉滑入同一行的新任务。
- 面板吞掉向隐藏 buffer 的文字输入、括号粘贴和 yank；Esc 每次撤销一层（确认、面板、chip），
  优先于原有撤回/停止含义，不创建第二个输入读取者。
- 有活动 turn 或面板时使用 live tick；只有静态 chip 时使用较慢 idle tick，不让长期服务导致持续高频重绘。
- 已确认用户 kill 经 AgentSession，不直接访问 registry；仅在明确保证后续通知可达时抑制即时回执。
  完成/清空/恢复期间的竞态处理属于运行时契约，展示不能自行猜测成功或消费通知。

## 动态工具历史、末尾状态与详情

- 普通消息、Read 批次、Bash／shell、Web 活动及同步 Explore 都属于同一滚动历史。
  执行块在发生处建立稳定 ID；shell 等需等待授权的执行块先显示 pending，Read／Web
  活动沿用原提示语义。运行中原地更新，完成后替换为既有最终摘要，不再另追加副本。
  审批、失败、拒绝、中断及图片读取保留原有分流。Web 人工取消必须原位结束运行块；
  拒绝文案被抑制不等于跳过活动状态清理，轮次收尾不能把 canceled 再记成 interrupted。
- 运行中输出摘要按视觉行预算裁剪（默认六行，工具可覆盖）；送入 Rich 的超长单行
  先按预算截取有界首／尾窗口，保留字形边界，省略明确标示。仅限制派生预览，不修改
  原始缓冲或详情。最终结果原有的首／尾预览规则不随 live 摘要一起改变。
- Bash／shell 及 output 读取结果显式启用 ANSI 展示解码：SGR 的颜色和文字属性先转换为
  Rich 样式，再按可见 cell 测宽、折行和裁剪；控制序列不占列，不改变外边距、分支缩进
  或视觉行预算。普通文件、Markdown、工具参数等不随共享组件自动启用此模式。
  `layout/ansi.py` 只接受 SGR；OSC（含链接／剪贴板）、DCS、光标及清屏指令被消费而不执行，
  末端 `ansi_rows` 过滤继续保留。原始工具结果与落盘内容不修改，不模拟终端光标覆盖。
  实时解码状态按调用及输入流保存，半截序列等待续片，环形缓冲移除旧行不丢剩余行的颜色；
  动画复用已解析的展示快照。详情按块顺序延续颜色，索引在线程中可取消，复制取解码后的
  可见文字来源；不返回 ANSI 或恢复被隐藏的正文。由 `test_ansi_output.py`、Bash 面板回归、
  `test_output_details.py` 的跨块／重排复制及 `test_fullscreen_pty.py` 覆盖。
- 历史顺序是「普通内容 → 当前轮执行提示 → Todo」。普通 append（包括通知与输出路由）
  统一插在两个末尾位置前；结束时执行提示以原 ID 转为普通完成记录，Todo 仍是最后一项。
  Todo 只显示最新清单，沿用自然顺序和紧凑上限，空 roster 才移除。两者都随历史滚走，
  不吸底、不占固定输入区。任意用户模态激活期间，视口只展示普通历史前缀，临时隐藏
  这两个末尾块且不留空行；数据、块 ID 和后台更新保留，关闭后展示最新状态。已转为
  普通历史的完成记录不隐藏。原固定执行窗口只承载用户主动展开的后台任务面板。
- 新内容上屏不抢上翻位置；动画只推进展示版本，不制造未读消息。拖选固定当时的普通
  历史前缀及最多两个末尾块，不能因为新块插在 Todo 前面就改变复制的身份或顺序。
- `ctrl+o` 全局切换摘要／详情，无需选中块；正常输入期间可用，审批／问答模态和后台
  展开面板期间不触发。草稿、附件与排队输入不变，切换取消拖选但保留阅读锚点；恢复
  会话与回滚替换历史但保留当前模式（D51），清空回到摘要。模式只属于当前前端，不进入配置、运行快照或模型上下文。
- 宽度改变后的重新索引可以临时回退摘要，但不能用摘要高度覆盖原详情锚点；原块 ID
  和行偏移单独保留，只有当前宽度的详情可用后才按其高度合法夹取，并在真正呈现后
  结束恢复。连续缩放以最新宽度为准；用户滚动、跳转、移动选区、切换模式或更换历史
  覆盖旧恢复意图。视口与复制共用实际展示选择，复制按冻结的块版本、帧宽度和展开
  状态判断；回退帧上新建选区复制的是摘要，不能从隐藏详情借用同一行号。
- Read 详情保留批次全部操作的展示目标、参数与状态，不展开文件正文、技能手册或 Git
  返回正文（D49）：首行仍是摘要，其下每次调用一行挂在 `⎿` 下，工具名按显示宽度对齐，
  后跟完整目标（文件路径、`pattern · 路径`、目录与通配、Git 仓库与参数），未成功的调用
  标出状态词；计划草稿在其行下列出正文，修订以 `-`／`+` 行列出前后文本。不输出原始 JSON。Bash 详情展示完整命令与可用结果；运行中只能展开现有缓冲，省略明确提示。
  `bash_output`／`shell_output` 详情表示该次读取的片段，不冒充后台命令从启动至今的完整日志；
  持久化正文须与该次读取的 `background_status` 组合展示，保留运行状态及退出码，且不随后续任务进展更新。
  详情正文只规范化一次：inline／错误回退正文已经处理完毕，前台原始落盘结果首次
  成功读取时才剥离工具退出码尾标；后台读取片段不采用该规则。ready chunks 重新索引
  不改正文，合法 stdout 末行即使形似 `[exit code: N]` 也不能被重复剥离。
- Write / Update 详情展示该次执行的代码或带行号的完整 diff；WebFetch 与 Explore
  （同步及后台完成通知）详情展示答案 Markdown，保留状态与限制，不重新执行工具。
  默认摘要仍遵循原有预算（包括 D38），审批后的完整审阅记录与成功结果抑制规则不变。
- 超长答案复用 `output.persisted.uri`；写入 diff 全文引用使用 UI 专用的
  `display_metadata.diff_output.persisted`，不进模型投影。`AgentSession.read_tool_output`
  只允许本运行的 `tool-output` / `subagent` 命名空间，并校验最终路径范围；TUI 不直接
  读文件、不从结果文本解析路径、不消费通知或推进后台 read offset，不改变模型侧上限。
  恢复时回放的录制事件与由历史合成的事件均透传引用（合成事件缺运行身份时取 journal 记录的 run），
  后台答案的运行身份取通知事件而非子运行的计量字段。
  缺文件、保存失败、源头截断或旧记录缺数据时保留可用内容并明确说明。
- 详情进入视口才加载；文件按 64 KiB 分段读取，UTF-8 边界完整，索引与布局测量在线程中
  完成。读取只由实际绘制帧触发，布局测量不启动 IO。纯文本仍按逻辑换行分块；格式化
  正文在线程中完整解析/渲染后按 128 个显示行切页，避免切坏 Markdown 结构、语法状态或
  diff 行号，主线程只取已准备行，不重复解析整篇文档。每份布局的可见页缓存最多八页。
  全文源缓存以四份、32 MiB 字符预算为目标（格式化结果另计已准备行的文字量）；正在显示的
  文档不为凑限额而反复卸载。初次格式化与极长文本仍有全量开销，不保证严格常量内存。
  收起／替换／退出取消加载，线程协作收尾；运行身份和展示代数阻止迟到结果写入新历史。
  格式化页面的复制按需复用原渲染源生成既有来源映射，同次选区的跨页复制共享映射；
  只复制当前可见文本，不返回原始 Markdown 或从收起块导出隐藏正文。

## 14 条设计不变量：各由什么守住

2026-10-05 起，测试保留关键接线与行为，不再把所有设计约定转换成源码扫描。
未列自动测试的约定仍适用于代码评审；删掉检查不等于证明现有行为测试等价覆盖它。

| # | 不变量 | 验证方式 |
|---|---|---|
| 1 | 单一 token 源 | 代码评审；不扫描颜色与字形字面量位置 |
| 2 | 无同名不同义 | 代码评审；不维护样式 key 交集白名单 |
| 3 | 单一实现 | 保留纯 renderable 包不依赖 console/display 的检查与共享导航 handler 检查；其余由评审判断 |
| 4 | 依赖单向无环 | `test_module_level_import_graph_is_acyclic`；headless 入口另有子进程 import 测试；不禁止函数内 import 写法 |
| 5 | 无跨模块私有名导入 | 代码评审 |
| 6 | 状态归属对象 | 生命周期、重置与回放测试；不锁模块级变量名单 |
| 7 | 字形规则按区域一致 | 代表性展示测试与人工快照检查，非全域保证 |
| 8 | 一符一义 | 人工判断；不维护字形同值白名单 |
| 9 | 导航语义共享 | 共享导航发现性、真实绑定、键盘和焦点行为测试 |
| 10 | 文案外置 | 代码评审；不扫描自然语言字面量 |
| 11 | 形态不硬编码 | `test_layout_counting.py` 的计数/词形行为；不扫描调用写法及镜像来源表 |
| 12 | 拼接不产生新语义 | `test_message_keys_are_all_in_the_catalog` 与翻译占位符检查；不检查目录孤儿条目 |
| 13 | 提示与绑定一致 | `test_key_placeholders_are_bound_on_the_surface_that_shows_them`、`test_help_key_rows_are_bound_on_the_input_app`；不锁键位拼写 |
| 14 | 一个文件一个被读取的理由 | 代码评审；无逐文件行数棘轮 |

### 自动验证的边界

提示检查只守「说了没绑」，不决定哪些绑定值得展示；共享导航是明确检查的例外。
静态消息 key 检查不穷举动态参数，导入图也不能证明所有运行期依赖无环。
颜色、字形、句式与内部代码组织的细小漂移不再全面触发 pytest，需在相关改动中评审。
截断、复制、审批正文、错误诊断、流式状态和真实终端生命周期仍保留行为测试。

## 渲染约定

- **console 不解析 rich markup**（D27）。打出去的每个裸 `str` 都是数据——命令
  写法、路径、工具参数、模型输出——`[...]` 一律按字面输出。要样式就用 `Text` +
  `theme.py` 的样式名，或 `Syntax`。
- **块装配只有一个构造点**：`blocks/result.py` 的 `block()` / `branch_row()` /
  `labeled_block()`。四种体形态按两条轴（挂什么连接符、头行后隔不隔空行）：
  `branch`（`⎿`，紧贴）、`rule`（`│`，隔空行）、`rule_flush`（`│`，紧贴）、
  `bare`（无连接符，隔空行）。
- **两套行语法并存且边界成文**（D10）：transcript 是事件流（一块 = 一次行为，
  `●` 标一个事件），slash 屏是按需查询的面板（无事件、无时间序）。不并轨。
- **间距只有惰性协议一套**（D21）：屏前按欠账补、屏尾只记账；`begin_screen` /
  `end_screen` 是屏的唯一进出口。助手正文开始时同样按未清偿状态补恰好一行空白，
  包括普通用户消息、steer 和静态通知留下的间距；已清偿时不重复补。
- **Markdown 段落边界保留一行空白**（D36）：普通段落与独立粗体小标题不再紧排；
  多个块间空行归一为一行，软/硬换行不升级成段落。静态文档、流式分片与结束尾部
  遵循同一规则，不按供应商区分；列表条目不额外增距，代码块自身的空白保留。
- **工具文字中性，颜色留给状态**（D37）：工具名称与说明用 `tool_text`，普通轨道、
  助手圆点、角色标签和 `/help` 去掉装饰色；风险短标签和风险轨道保留颜色，详细说明
  用正文色。品牌橙只留给横幅及交互状态；Markdown、语法、diff 和输出自带颜色不变。
- **margin 是 `print` 的一等参数**：`margin=False` 顶格，`marker=` 在首行
  左 gutter 放块头字形。没有逃逸上下文管理器。
- **模态按审阅需要分配空间**（D43）：默认替换底部输入／执行区，保留聊天，隐藏状态栏（D44）；
  计划审批固定全屏，计划反馈输入仍停靠底部。文件写入及 Bash/Shell 审批按完整预览、菜单及边界／间隔的实际渲染高度
  自适应，不看原文件行数：高度为所需高度与可用屏幕高度的较小值，超过半屏不跳成全屏；
  剩余空间保留聊天，内容占满可用高度时隐藏聊天，超长预览滚动。resize 按当前宽度和高度重新测量。
  Bash/Shell 命令按实际视口宽度软换行，包括无空格长参数；捕获以当前 Application 宽度为准，避免 Rich 宽度不一致造成裁切。
  折行不改执行命令或执行记录的摘要上限，由 `test_approval_bash_layout.py` 覆盖窄屏、宽字符、宽度差异及 resize。
  普通停靠模态仍按需收紧：A 为终端行数（不再扣状态栏），上限为 `min(A-1, max(6, A//2))`，
  极小空间钳位到至少一行，操作优先。正常尺寸下决策菜单固定，受限时随选中项滚动。
  问答的题干／说明与选项分区：`PageUp/PageDown` 或正文区滚轮独立回看，不改变答案选择；
  `Ctrl+PageUp/Ctrl+PageDown` 或选项区滚轮读取长选项，不移动所选答案；即使只剩一行也不能跳过中段。
  方向键、数字选择、确认／勾选恢复跟随选项；自定义输入期间仍跟随编辑光标。切题复位两区阅读位置，
  提交确认页不保留上一题正文。独立阅读不得修改格式文本缓存中的真实选择光标。
  模态期间键盘只作用于模态，聊天和预览滚轮按区域分发；禁止新建聊天拖选，关闭后恢复。
- **模态不显示状态栏，也不提供模式切换快捷键**（D44）：主应用 `ModalHost` 激活期间，
  审批、问答、选择器与反馈输入隐藏整个状态栏，不保留空白占位，也不显示 `shift+tab mode`。
  模态内 `Shift+Tab` 不改变审批模式、不自动批准；普通输入仍可切换，计划审批中的显式
  `approve + auto edits` 选项保留。无常驻 controller 的带 label 子输入也遵循此规则。
  关闭后按最新状态恢复完整栏；不清除复制／退出确认提示状态或计时器。
  后台任务展开面板不属于 `ModalHost`，无其他模态覆盖时保留完整状态栏，操作提示在面板自己的边框上；非 TTY 不变。
- **模态隐藏 Working 与 Todo，授权选项采用紧凑动作行**（D45）：末尾可见性由
  `ModalHost.active` 驱动，布局、滚动和复制快照共用同一可见前缀；不删除再重建块，
  不暂停计时，不因隐藏/恢复制造未读，不覆盖模态内的用户滚动。所有用户模态适用，
  后台任务展开面板不适用。授权选择行显示数字快选编号，动作与说明结构化传入，
  选中只突出光标、编号与动作，说明保持灰色、不加粗；动作列按显示宽度对齐。
  预览后留一行间隔，小屏可压缩该间隔以优先保证操作可见；间隔参与面板自适应高度计算。
  普通选择器和问答外观、非 TTY 文本与所有授权行为不变。
- **审批边界是停靠面板的边框，与正文轨道独立**（D47）：常驻应用中，所有审批、`/model`
  `/effort`、run/checkpoint 选择器、问答向导与反馈输入都由 `controls/frame.py` 包框，顶边写标题
  （审批为 `approval`，计划审批为 `plan review`，选择器沿用菜单标题，向导为 `questions`，
  反馈输入为其 label），底边放键位图例；菜单与向导内部不再重复标题行和提示行。危险安全审查
  以 `frame.border.danger` 着色边框。边框固定在模态顶部和底部，不随预览滚动；预览按框内宽度
  渲染（`capture_menu_header` 的 `at_width`），D32 的预折同样按框内宽度。全屏计划审批只保留
  通栏标题线；终端小于 40 列或 10 行时退为标题线，矮于 4 行时边框整体让位，操作项始终可见。
  加框菜单为当前页每个选项保留一行（受模态上限约束），图例不再挤占选项。边框不进入审批后的
  决策记录或批次汇总；非 TTY 与无常驻应用的独立菜单仍完整打印预览及原通栏顶线。
  `test_modal_host.py::test_approval_top_rule_stays_fixed_while_scrolling` 覆盖停靠／全屏、翻页／滚轮与 resize。
- **工作区外审批采用紧凑信息区**：仅由 `OUTSIDE_WORKSPACE` 触发，标题末尾以 muted
  显示 `· outside workspace`，无独立警告行或字形；解析目标与请求路径不同时仍另行完整显示。
  只读详情无轨道，`read_file` 不展示 `offset`／`limit`，其余工具保留非路径参数。
  写入说明紧贴完整代码／diff，仅预览带竖线；错误和无差异说明不套代码轨道。
  窄屏自然折行，不截断目标。上述样式只属于瞬态审批，获批记录保持原标题和布局，
  不带越界提示或解析目标；工作区内、Git metadata、授权默认值与菜单行为不变。
- **全屏应用内的选单 header 独立滚动**：`menu_header.capture_menu_header` 返回按宽度
  缓存的离屏预览，不因过高而提交到聊天；`PageUp/PageDown` 和预览区域滚轮可翻阅。
  文件审批正文／diff 默认不截断，包括 preflight 复用路径；执行结果与历史摘要上限不变。
  非 TTY 仍打印完整预览。独立控件测试用的非全屏宿主保留高度回退，正式 REPL 不运行该宿主。

## 会话提醒展示

事件字段与兼容规则见[前端事件目录](frontend_integration.md#会话提醒)，计时和恢复见
[运行时契约](agent_reference.md#session-reminders)。提醒没有专用 chip 或面板。

每条通知独立成块，保留完整消息文字与次数；到期显示保存的 delivered_at（日期、秒和 UTC 偏移），
不显示成“精确执行时间”，最后一次明确标记。失效通知显示原因及不会再到期，不重建 timer。
工具结果将 ID、真实状态、间隔、次数和 next_due_at 放在消息预览预算之外；create 消息预览三行，
list 每项两行、前五项加精确省略数，pending 明示等待投递。cancel 展示实际返回状态，
不把已完成/失效说成刚取消；旧或不识别的数据有可见回退，不改变模型结果。

## 网页问答展示

`WebFetch` 的新结果由 `display_metadata.web_fetch` 驱动；renderer 不访问缓存、runtime 或模型客户端。
审批保留完整 query 与 URL，运行浮层显示来源和问题。头行显示域名、耗时，
缓存命中增加简短标记。成功、部分读取、失败和超时均另起 `⎿` 行显示状态，
头行不重复状态；实际限制或原因接在状态之后，额外保存错误另起说明行。
状态与首条说明合计最多 2 个视觉行，其余说明各自最多 2 行，使用既有截断标记。
默认不展开答案预览、模型、tokens、时间戳、内部行号、完整问题或资源路径，答案由主模型统一呈现。
状态和缓存文案来自语言目录，时长使用已有 layout 格式化规则。
抓取异常使用独立的 `display_metadata.web_fetch_error`，避免改变 `web_fetch` metadata
触发答案持久化的行为。旧错误从调用参数补来源；旧成功结果继续走 `[Fetch]` / `[Content]` 解析路径。
回归由 `test_tool_renderers_web.py`、网页活动事件测试及成功／部分阅读／失败的工具快照场景覆盖。

## 验收：改 TUI 之后跑什么

```bash
uv run pytest tests/tui
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

外观是否变了，由**渲染快照**回答（快照是可再生成的产物，不入库）：

```bash
uv run python -m tests.helpers.tui_snapshot --out /tmp/a   # 改动前，在其 commit 现场
# ...改动...
uv run python -m tests.helpers.tui_snapshot --out /tmp/b
diff -r /tmp/a /tmp/b
```

场景及产物数量见生成的 manifest；包含 transcript 块、slash 屏、审批面板、live region、
markdown、原语表及全屏聊天/未读/窄屏/长审批预览。`tests/tui/test_snapshot_facility.py` 检查
唯一命名、生成确定性、环境恢复与代表性交互布局，不再强制每个 handler/renderer 登记场景。
双次生成一致只能发现非确定性，不能替代历史画面对比，也不能据此删除独立的渲染行为测试。
Git 提交号和工作区状态只打印到 stdout，不进入 manifest 或画面产物。Git 查询失败不阻止
生成：提交号不可用显示 `unknown`，工作区状态不可用显式显示 `(working tree status unknown)`，
不能把查询失败当成 clean。`tests/tui/test_snapshot_cli.py` 独立验证这些状态，不继承快照设施的
POSIX-only 文件级标记。

纯重构要求 `diff -r` 零输出；有意的外观变更要能逐条对应到下面裁决表里的一条
决策（或一条当场做出并补进表里的新裁决），对应不上的差异按缺陷处理。

`test_transcript*.py` 覆盖展示、流式、滚动与替换；`test_modal_host.py` 使用真实按键解析，
`test_fullscreen_pty.py` 使用系统 PTY 验证单次备用屏幕、正常/异常退出及鼠标/光标恢复。
PTY 需要系统终端设备权限；macOS 沙箱禁止 `openpty` 时必须单独申请相应测试执行权限，
不能删除断言或静默跳过以取得绿灯。`test_transcript_copy_map.py` 验证软折行来源及
显示等价，`test_transcript_selection.py` 验证快照／跨屏／缓存，`test_chat_selection.py`
经真实 SGR 输入验证捕获、滚动和释放，`test_chat_copy.py`／`test_clipboard_write.py`
验证串行写入、关闭与各平台参数。系统剪贴板真实集成、原生终端选择和不同终端模拟器
仍需人工验收；模拟后端不等同于对应操作系统的实测。

## 附录：裁决表

统一重构期间做出的、今天仍然成立的设计裁决。保留它们不是为了记录历史，而是因为
每一条都否决过一个看起来同样合理的方案——不写下来，下一个人会把否决过的方案当
新想法重提。正文里的约束是**结论**，这里是**为什么不是另一种**。

源码与测试同时引用 `D<n>` 裁决和正文的不变量编号，二者都保持稳定。
新增裁决在表尾续编号；已裁决条目不作语义重写，推翻时新加一条并注明替代关系。

| 编号 | 裁决（日期） |
|---|---|
| D1 | live tail 中 stderr **不单独着色**（2026-08-13）。删掉零消费者的 `toolbar.tool.stderr`，认可渲染层统一渲染的现状；那个 key 断言的着色约定早已被渲染层否定 |
| D2 | markdown 标题两级口径（2026-08-14）。h1 = bold underline（章级），h2–h6 维持 bold 同貌（节级）。不引入颜色阶梯，未选「语法前缀显层级」方案 |
| D3 | 只恢复链接、不恢复斜体（2026-08-14）。链接文字加 underline（`hyperlinks=True` 下活着的 key 是 `markdown.link_url`）；`*斜体*` 维持与正文同貌，因为 CJK 斜体在终端字体下不可靠 |
| D4 | live region **全 Unicode**（2026-08-14）。废除 `_TASK_PANEL_GLYPHS` 的 ASCII-only 规则——同一多行区域的 `●`/`⎿`/`›`/盲文 spinner 已长期稳定，规则事实上唯一的遵守者是面板自身。任务面板并轨 transcript 的 turn-marker 词汇（`✓` done、`◐` running、新增 `○` pending）。代价是接受 legacy Win32 PowerShell 字体的宽度误判风险 |
| D5 | 默认 locale = `en`（2026-08-14）。wizard 原有的中文条目先逐字节进默认目录（让搬迁阶段的快照零差异成立），再由后续的外观阶段归位到 `zh_CN/` 并给 `en` 补英文 |
| D6 | `/messages` 与 `/tools` **保留原始工具名** + 屏级标记（2026-08-14）。两屏在 section rule 之后各加一行 muted 说明。理由：`/tools` 列的是注册表，原始名就是工具身份——MCP 配置、模型看到的名字、审批标题与审计记录用的都是它，curated 表只是终端显示层的转换 |
| D7 | 列表导航越界**统一钳位**（2026-08-14）。审批菜单的首尾常是「批准」与「取消」，环绕过去正是最危险的相邻；面板本来就钳位，理由是任务完成时行会自己漂移，边缘按键会跳到远端。落在四个表面：select 页内、wizard 的行与题步、面板的行与分组、状态栏芯片 |
| D8 | turn 完成词与流式状态词的**随机轮换保留**（2026-08-14），登记为有意设计；两处避重复的实现收敛为 `layout/text.rotate_word` 一份。**完成词的选取已由 D50 改为按 turn 确定**，流式状态词仍随机 |
| D9 | accent 橙**禁止用作数据高亮**（2026-08-14）。收紧为「人类视角 + 非交互静态标记」（横幅、`/help` key 列、user/artifact 标签、排队输入标记、输入框选区），数据一律 body；hash 摘要随裁决改 body。**装饰色范围已由 D37 收紧**：仅横幅品牌与交互状态保留橙，`/help` 和角色标签改中性。 |
| D10 | slash 屏**不并入** transcript 块语法（2026-08-14）。transcript 是事件流（一块 = 一次行为，`●` 标一个事件），slash 屏是按需查询的面板（无事件、无时间序），两类屏性质不同。落地形态：`/messages` 的元数据并轨 `key=value`（`assistant → tools ['read_file']` 改为 `assistant  tools=read_file`，去 Python repr），序号前缀 `[i]` 作为列表语法保留 |
| D11 | 文案目录承载形式 = **模块内常量表**（2026-08-14），文案条目与词形数据同形。不换 JSON 资源或 gettext：本仓发 Cython wheel，JSON 要走 package-data、gettext 要编 `.mo`，两者都与既有构建链路相冲 |
| D12 | locale 来源 = `~/.austere/setting.json` 的运行期 knob（2026-08-14）。不开 `LANG` 探测例外（仓库已废除参数类环境变量）、不加 CLI flag。**至今未接线**：`resolve_locale(None)` 恒返回 `en`，接线要改 `app/config.py` 与 `cli.py` |
| D13 | 工具显示名（`Read`/`Bash`/`GitLog`）**不可翻译**（2026-08-14），留在 `layout/naming.py`。它们是标识符的展示形式而不是句子；同一批名字喂审批标题、安全审查与审计记录，翻译会让审计记录随 locale 变 |
| D14 | 复数 = **CLDR 类别键 + per-locale 规则函数**（2026-08-14）。条目写成 `{"one": …, "other": …}`，每个 locale 模块自带 `plural_category(n)`。不引入 babel/ICU（多一个运行期依赖要进 Cython 打包链路，且当下无第二种语言可验证），但数据形状与 CLDR 兼容：将来加俄语只需该 locale 补 `few`/`many` 并换规则函数，**调用点一行不动**。前例是 gettext 的 `Plural-Forms:` 头本就由翻译者提供规则表达式 |
| D15 | 省略号统一 `…`（2026-08-13），入 `GLYPHS["ellipsis"]` 作唯一定义点；单行截断按 **cell** 计数，落 `layout/text.py` |
| D16 | 时长**整秒制**单一格式化器（2026-08-13）：`0 → 0s`；`<1s → Nms`；`<60s → Ns`；`≥60s → Nm Ns` |
| D17 | prompt_toolkit 的具名 ANSI 色**统一为 truecolor**（2026-08-14）：`control_bright`→`#eae4d6`、`control_completion_accent`→`#dcb870`、`control_ghost`→`#6a655d`。具名色的实际颜色随终端主题浮动且 rich 不可解析，两套颜色词汇并存会让色板失去单一来源的意义 |
| D18 | 钳制预算单位**统一视觉行**，各表面的数字各自保留（2026-08-14）。源行预算拦不住单行 1000 字符撑开的块；预算值本身是各表面自己的取舍 |
| D19 | 省略脚注**两族按方向对称并各带精确计数**（2026-08-14）：下方省略 `… N more line(s)`、上方省略 `… N earlier line(s) omitted`。无计数变体消亡——流式窗口一直在精确累加滚动丢弃的行数，只是渲染处把它布尔化了 |
| D20 | `⎿` 统一 2 列缩进 + 统一不补行尾空白（2026-08-14）；`│` 与 `⎿` **两形态保留**——前者是附属于块的结构体（参数表/diff/写入预览），后者是从头行长出来的输出，语义不同不并轨 |
| D21 | 屏级间距**全交惰性协议**（2026-08-14）：屏前按欠账补、屏尾只记账不打空行。「空 live region + 输入框」纳入协议（无内容但欠账时补一行空），屏与输入框的空隙由协议而非屏自己提供。后台完成通知等静态输出留下的 `text` 尾部在后续工具／批量摘要前同样补恰好一行空白；正常正文流由 `hide()` 清偿并清账，不重复补。由 `test_events_spacing.py` 的文本／保留式历史／事件回放矩阵及 `test_display.py` 覆盖 |
| D22 | 键位名排版 = **Title case + `+` 连接修饰键 + 裸箭头对**（2026-08-14）：`Esc` / `Enter` / `Ctrl+J` / `Shift+Tab` / `Alt+V`、`↑↓` / `←→`。**大小写已由 D34 改判为全小写**，其余两半仍然有效。与 `/help` 左列既有写法一致，选它就不必连带改那一列。键位名住 `keys.py`，目录条目只以具名占位符引用 |
| D23 | 常驻提示与键位**单一键位表 + `/help` 列全**（2026-08-14）。banner 保持精选一行（选进哪几条已由 D33 改判为「固定两条 + 轮换一条」）；`/help` 拆「命令」「键位」两节。「列全」的口径：键位节覆盖常驻输入框的全部绑定，加上三个列表控件**共享的**导航约定（`h j k l`、`1-9`）；模态控件自己的确认/取消键由各自图例说明，不在这一节重复 |
| D24 | wizard 答案文本与展示标点**分家**（2026-08-15）。`build_answer_text` 拼出的串会进工具结果喂模型并被持久化，同 D13 对审计记录的顾虑——自定义前缀与连接符是固定英文常量（`custom: ` / `; `）；`interaction.py` 的 `：` 相反，纯粹是屏上排版，进目录成为 per-locale 条目。**这两个常量已随答案形状迁出渲染层**，住 `core/tools/implementations/user_question/answers.py`——每个前端都要拼同一个形状，判据本就不是渲染决定 |
| D25 | **建** `messages/zh_CN/`（2026-08-15），哪怕 D12 未接线、暂时没人能选中它。i18n 接口在只有一份目录的条件下会被设计成事实上的常量表，一份真实的、只翻了一半的 locale 是唯一能证伪它的东西。结构守卫同时扩展到非默认 locale：键必须是 `en` 的子集、模板可渲染、不得出现裸键位写法 |
| D26 | wizard 内联编辑器 = **`Document` 建模 + 显式绑定**（2026-08-15）。保留 `FormattedTextControl` 渲染，把「光标跳哪、一次删除吃掉哪段」交给 prompt_toolkit 的 `Document`（纯函数、不需要 app），词边界不写第二份实现。不改真 `Buffer` + `BufferControl`：能白拿整张 emacs 默认表，但滚动锚点、行数记账与吞噬层全部要重做，渲染必然改。多行粘贴**折成空格 + 提示一行**——改写过就必须说出来，静默改写与它替换掉的那个静默丢弃是同一类沉默 |
| D27 | `AustereConsole` **不解析 rich markup**（2026-08-15）：`create_console()` 带 `markup=False`。这个 console 打出去的每个裸 `str` 都是数据（命令写法、路径、工具参数、模型输出），而 rich 默认把 `[...]` 读成样式标记，全仓零处有意的 markup 字符串——这项功能只会吃掉内容。取 console 单点而不是让某个原语走 `Text()`：那只堵一个原语，`/stats`、`/runs` 的字段值与工具参数值同样在裸 `str` 路径上。不影响显式的 `Text.from_markup` 与 `Syntax` |
| D28 | 失败块的**正文回 `body`**（2026-08-15）。状态色只由头行与轨道承载，四个 `ClampedOutput(style="danger")` 调用点（`blocks/result.py`、`tools/renderers/execution.py`、`tools/renderers/subagent.py` 两处）统一。否决「正文继续染红」：失败信号已由头行（红 `●` + 结局词 + `exit N`）与 `left_rule.danger` 轨道各说一遍，第三遍的代价是最该读的诊断文字最难读，且盖掉正文自带的颜色（diff、路径）。`tail=True`（失败保留末尾行）是另一条正交的取舍，不受影响 |
| D29 | turn 级 `✕` **按结局分色**（2026-08-15）：`error` → `danger`，用户主动停下的 `stopped`/`canceled` 保留 `warning`。原实现三值同色，使「我停的」与「它炸了」不可分；而工具级失败早已用 danger，turn 级更轻等于把升级方向倒过来。着色只落在字形上，结局词维持 `muted`——`✓` 那条路径的词同样是 muted，字形承载结局是既有结构，不为这条改它。结局域是封闭四值（`core/runtime/event.py` 的 payload 约定） |
| D30 | `control_ghost` **从 `subtle` 分家**（2026-08-15），取 `#888277`，替代 D17 给它定的 `#6a655d`。D17 只统一了 control_* 的**色彩空间**（truecolor），没定值；theme.py 原注释把「是否合并按消费面裁量」挂起——auto-suggestion 是要读的**正文**而不是结构字形，这就是那个消费面。`subtle` 承担的竖条/分节线/分隔符在 3:1 够用，正文要按 WCAG AA 的 4.5:1 算（原值对 `code_bg` 仅 3.00）。新值保 `subtle` 的色相与饱和只提明度：对 `code_bg` 4.55、对纯黑 5.51，且仍明显暗于 `muted`，`ghost < muted < body` 的层次不变 |
| D31 | live region 的**边界线封满整行**（2026-08-15）。wizard 顶线与审批面板的顶线不再守 transcript 的 2 列边距——它们与常驻输入框上下那两条（`controls/input_app.py` 的 `Window(char=…)`）是同一种线，而那两条一直是通栏的，两种写法并存正是要消灭的分歧。落地形态：wizard 直接按终端宽度铺字形；审批面板把顶线从 `panel` 里拆出来，单独走 `console.print(margin=False)`——留在 `panel` 里就会被 `OutputMargin` 两边各缩 2 列。区分口径是**边界 vs 正文**：`layout/section_rule()` 那一族（`/help`、`/stats`、`/runs` 的分节线）是屏内容，继续守边距 |
| D32 | wizard 选项行的续行**挂在文本列下**并由渲染层**自己预折**（2026-08-15）。续行原本回到 4 列 gutter，折下来的文字跑到编号与 mark 的下方，读起来像新的一条而不是同一条的延续；改为挂在该行首字符所在列（光标槽 4 + 编号与 mark 5 = 9），宽度从字形现算，不硬编码。预折而不用 Window 的软换行，是因为 `UIContent.get_height_for_line` 用整除估算行高，而真实渲染逐字符换行——2 格宽的 CJK 字跨不过边界，每行浪费 1 格；缩进越深剩余宽度越窄、误差累积越快（36 列 / 缩进 9 的中文选项估 5 行、实渲 6 行），滚动按错的高度算，↓ 到自定义行时光标会整个滚出视野。标题与 why 一直是自己预折的，选项是最后一个依赖软换行的静态行。仍在编辑中的自定义行保留软换行（`[SetCursorPosition]` 夹在文本中间，预折会打断锚点），它的续行缩进走按逻辑行号登记的映射 |

| D33 | 启动横幅 = **固定两条 + 轮换一条 + 自带开屏空行**（2026-08-15），修订 D23 的「精选一行」的**内容**而非行数。固定的是每次会话都真的会用到的 `/help` 与 `/exit`；其余按「不说就发现不了」进轮换池（`newline` / `clear_input` / `paste` / `approval`），每次启动露一条，走 `rotate_word`（与流式状态词同一原语，快照 harness 对 `layout.text.random` 的桩因此同样把它钉死）。判据是**一堵墙会被整体略过，一条会被读完**：九条并排时用户一条都没读，轮换几次会话就走遍全池。Esc 家族三条**退出横幅**——`stop` 由 spinner 的 `live.exec.stop_hint` 在真正用得上的那一刻原样说一遍，横幅里是纯重复；`retract` / `rollback` 随它退到 `/help` 的键位节（全表本就在那儿），三条目录条目一并删除。装箱规则落 `layout/text.pack_label_rows`（按**条目**而非按词——Rich 的自动换行会把 `ctrl+j newline` 劈成两半、`·` 孤零零留在行尾）。提示行与竖条块一样**顶格**（`margin=False`），不吃 transcript 的 2 列边距——缩进过一版，读起来像竖条块漏掉了自己那根竖条；赤陶竖条只圈身份那两行，accent 仍只干一件事。分隔符同时从 `muted` 退到 `subtle`（结构字形那一档）。开屏空行是 D21 惰性协议的补充而非例外：横幅通常是会话第一次打印，上面紧挨着用户的 shell 提示行，此时无账可还，于是**只在没有欠账时**自己打一行；前面有通知行时照旧由 `begin_screen` 还，不叠加 |
| D34 | 键位名排版**改判全小写**（2026-08-15），推翻 D22 的 Title case：`esc` / `enter` / `ctrl+j` / `shift+tab` / `alt+v`。D22 的其余两半（`+` 连接修饰键、裸箭头对、键位名只住 `keys.py`）不变，改的只是大小写。理由是同一行里的大小写分歧：`ctrl+j newline`、`/help for commands` 中键位写法与它周围的提示正文、命令写法本是同一档信息，Title case 让键位在每行里跳出来一次，而它并不比它解释的动作更重要。小写与键帽上实际印的字无关——那从来不是取值依据（`kill` 一直写 `x`）。历史上曾用裸键位拼写扫描检查一致性，小写 `enter` / `space` / `tab` 与普通词同形，无法可靠区分。该扫描已于 2026-10-05 退役；排版约定不变，键位提示与真实绑定仍有自动检查 |

| D35 | 只读工具的审批与聚合解耦（2026-10-01，修订 2026-09-17 的暂存块规则）。现有只读批次中的文件、目录、搜索、Git 和技能调用在 `APPROVAL_REQUIRED` 时保留原批次与历史块，仅标记审批请求；人工批准和自动放行均在成功后统一计数，审批面板不切断批次，也不新增 `approval · Tool` 仪式行。取消/拒绝、失败、图片及未完成中断仍独立保留目标和结果，失败项不进入成功计数，取消只记一次 `canceled`。正文、非批次工具、通知与轮次结束等真实边界不变。`write_plan` / `update_plan` 的成功草稿调用也纳入这一展示批次，分别按调用次数记 `Wrote plan N times` / `Updated plan N times`，实时用 `Writing plan` / `Updating plan`，单次为 `1 time`；不按文件去重，不重复展示正文或 diff，提供的文件名仅在实时最近操作与展开详情中保留。进入／退出计划模式及其他写入工具不纳入，计划审核面板、实际授权和持久化语义不变；批次名单不是安全分类。文件系统/Git 授权头统一带目标，显式 `repo_path` 也进调用摘要；原因由 core 的瞬态 `risk_resolution` 提供，不由 TUI 重算路径或从 `DANGEROUS` 猜测。**区外原因仅属于审核面板**，不附加到最终记录，获批写入提交的审核内容块也不带它。非 TTY/超高面板仍按既有规则留在 scrollback 供完整审阅，不为去重截断预览。完整事件回放使用同一授权事件处理器；只有语义历史时保留聚合降级，不猜测人工/自动批准，也不扩展持久化格式（**取消记录已由 D51 按拒绝原因还原**）。由 `test_approval_read_only.py`、`test_approval_scope_context.py` 和 `approval/outside-*` 快照覆盖。 |

| D36 | Markdown 阅读舒适度（2026-09-24）：标题、strong 和表头用 `markdown_strong`（终端默认前景色）并保留 bold，h1 仍带下划线，不按标题层级增加色阶；行内代码与 kbd 经终端预览确认改为明亮紫蓝 `#ccccff` 并显式 `not bold`，包括嵌在标题、strong、表头中的情况。正文、工具色、输入控件和代码块高亮不变。普通顶层段落恢复一行空白，多个块间空行归一；取消「只有结构块保留间距」的规则，不修改源文本，也不按模型分流。Rich 容器闭合子元素引入的首行空白按解析 token 识别并去除，不根据表格边框字形猜测；代码块仅去掉末尾行终止符，保留内部首尾空行。中文折行、块间距与静态/流式一致性由 `test_markdown.py`、`test_display.py` 覆盖；纯主题/色值检查已退役，样式由人工快照对比验收。 |

| D37 | 工具文字灰白化（2026-09-24）：`tool_text` = `#bcb8b0`，`label.tool` / `tool.name` 不加粗，审批头保留粗体；普通工具轨道用 subtle。`tool` 蓝保留给进行中标记与脉动，不再承担身份色。助手及多任务完成汇总圆点、消息角色、帮助键名全部中性；横幅品牌橙和输入选区、排队、补全等交互状态保留。安全审查仅短结论着红/黄，原因、分类内容与证据回正文；节点失败、崩溃后未知调用、拒绝与回滚说明同样处理。没有其他状态信号的预览错误/边界提示使用彩色警告字形加中性说明，原有风险轨道不变。Markdown、diff、语法高亮、原始工具输出及审批行为不改。样式解析断言、审批/事件/回放测试与前后快照共同验证边界。 |

| D38 | Explore 与 WebFetch 完成记录精简（2026-09-26）：Explore 同步／后台成功只保留任务标签、调用数、耗时，不展开答案、URI、task id 或完整成本条；异常另附状态和最多 2 个视觉行的原因预览。后台启动确认和运行中进度不变，完整结果、计量及资源引用仍保留。explorer 按输出契约直接返回事实，不再为展示强制首段摘要。WebFetch 成功合为域名、耗时及可选缓存标记一行，部分读取／失败／超时明确标识，实际限制和保存失败各保留短预览；阅读模型与 tokens 留在 metadata 中。状态色、审批完整参数、模型可见文本与答案持久化规则不变；旧结果继续可回放。不将这一预算推广到 WebSearch、Bash、写入差异或通用工具。 |

| D39 | 完成状态独立分支行（2026-09-26），修订 D38 的单行布局：Explore 同步／后台完成与 WebFetch 新格式均保留信息头，所有完成状态显式换行显示为 `⎿ completed/partial/partially read/failed/timed out`，必要原因接在状态之后。头行不重复状态；不依赖终端宽度自动折行。原有答案隐藏、计量保留、异常预览预算、URL 解析失败回退及后台启动／运行中展示不变。宽／窄终端、通知与回放测试共同守住换行。 |

| D40 | Skill 聚合与 Explore 启动记录中性化（2026-09-26）：成功的 `skill` 与相邻文件／搜索／Git 只读调用共用批次，实时汇总使用 `Loading N skills`、最近明细保留技能名，历史仅记 `Loaded N skills`（按成功调用次数计数，单次同规则）；说明正文不入展示，失败仍独立保留名称、错误和提示。Explore 单条／批量后台启动确认圆点统一为 `muted`，它记录已发生的启动，不表示当前仍在运行；实时进行中色和脉动、成功绿／异常红不变，块间距不变。运行回放复用同一事件链，无运行元数据的内存回放降级规则不变。由批次、词形、Explore 事件最终色值、回放测试及 transcript 快照覆盖。 |

| D41 | 单应用全屏聊天（2026-09-30）：交互式 TTY 直接采用备用屏幕，聊天由会话内展示模型保留并按视口布局，非 TTY 保留文本输出。审批、问答和子输入共享主应用，长预览独立滚动，替代 D35 中 TTY 超高面板退回 scrollback 的约定。上翻停止跟随，显式回到底部或发送新消息恢复；resume/rollback 替换展示、clear 清空，退出只留恢复提示。Markdown 未稳定尾部可更新，重试可撤回失败尝试；文本路径仍遵守不可撤回语义。保留现有颜色、工具摘要、隐藏推理、审批与持久化契约；不新增历史数据库、跨会话浏览器或应用内跨屏复制。 |

| D42 | 聊天拖选自动复制（2026-09-30）：替代 D41 的“不提供应用内跨屏复制”边界。仅聊天历史支持左键拖选、边缘自动滚动、跨屏选择与松开自动复制；输入框、模态和执行区不变。来源映射区分软折行与逻辑换行，不从行长猜测，不恢复隐藏或截断内容。拖选固定展示版本但不停运行；尺寸／模态／历史破坏性变化取消。写入本机剪贴板，系统命令通过 stdin 接收文本并带超时，异步串行、退出有界收尾；不实现远程 OSC 52。无选区时的视觉输出、非 TTY、工具摘要与持久化契约不变。 |

| D43 | 模态按审阅内容分配空间（2026-09-30）：普通审批、问答和选择器停靠底部，短内容不撑满屏幕；计划审批固定全屏；文件写入及 Bash/Shell 审批按完整预览与菜单的渲染高度自适应，最多占满可用屏幕，剩余空间保留聊天，resize 重新测量（2026-10-03 修订，替代打开时按半屏阈值固定模式）。正文独立滚动，菜单保留操作区域；范围内 preflight 与独立写入审批预览均默认保留完整 diff，不改变执行结果摘要上限或审批数据通道。模态期间聊天可滚轮回看，但不启动拖选、不夺焦点；关闭保留草稿、附件、排队输入与阅读状态。由 `test_modal_host.py`、`test_chat_selection.py` 及文件预览／provider 测试覆盖。 |

| D44 | 模态隐藏状态栏（2026-09-30）：修订同日“只保留审批模式”的决定，所有主应用模态隐藏整条状态栏及占位，不显示或绑定模式切换快捷键；普通输入仍可切换，计划审批保留显式 `approve + auto edits` 选项。停靠高度不再扣状态栏预留行，短内容仍按需收紧；关闭、取消及异常后恢复最新状态，不清除复制／退出确认的内部状态。带 label 的交互式子输入遵循同一规则；后台任务展开面板及非 TTY 不变。由真实按键、模态高度边界、一行选项区滚动、状态恢复与成对快照测试覆盖。 |

| D45 | 模态末尾状态与授权动作层级（2026-10-01）：所有用户模态临时隐藏聊天末尾的 Working/Todo，不改变其身份、数据和更新；呈现帧固定可见范围，关闭后按最新状态恢复，未重绘时复制仍以已显示内容为准。授权菜单采用灰白紧凑单行：数字编号对应现有快选，动作名与说明分层，预览后留一行可压缩间隔。不扩展到普通选择器/问答样式，不改变授权默认值或确认/取消语义。由视口、模态、复制、菜单样式及 `fullscreen/approval-active-*` 三种尺寸组合快照覆盖；PTY 验证数字取消与 Enter 批准。 |

| D46 | SSH 文本复制（2026-10-01）：修订 D42“不实现远程 OSC 52”的边界。本机仍用系统工具，SSH 复用选区与串行复制队列，经主 Application 原始输出发送有界 OSC 52；不写服务器剪贴板、不查询客户端、不启动第二个输入读取者。支持直接连接及显式 tmux/screen 嵌套链，客户端能力和权限由用户配置；不支持时保留终端原生复制。远端仅提示请求已发送，不谎报已复制；失败不泄露内容，退出后不再发送。协议、真实复用器 PTY、拖选、生命周期与消息目录测试共同覆盖。 |

| D47 | 停靠交互面板统一圆角边框（2026-10-15），修订 D31 的「边界线封满整行」与 layout 的「no boxed panels」适用范围。后台任务面板、审批、`/model`/`/effort` 等选择器、问答向导与子输入改由 `controls/frame.py` 的 `framed()` 包框：顶边写标题，底边放图例与状态说明，取代各自手画的通栏顶线和菜单内提示行；全屏计划审批只保留通栏标题线（`title` 模式）。小于 40 列或 10 行时自动退为 `title` 模式，矮于 4 行时整体让位，保证操作区可见；加框菜单为当前页每个选项保留一行，图例不挤占选项。聊天记录与工具渲染不加框——多个框在事件流中争夺注意力、吃掉留白，框只用于同一时刻只有一个、需要用户操作的界面。字形 `frame_*` 只住 `GLYPHS`，样式 `frame.*` 只住 `controls/style.py`。由 `test_frame.py` 与各面板的成对快照覆盖。 |

| D48 | 后台任务面板改为带框停靠面板（2026-10-15），修订「后台任务面板」一节的图例位置与行文法。图例从状态栏移到面板底边：原先挤在状态栏尾部、不参与降级，80 列下 `esc close` 会被裁掉；状态栏只在 chip 聚焦时提示 `enter open`。组名与运行数写在框顶边，行内不再重复工具名，task id 退出列表行（详情页承载）；选中行整行高亮，元信息右对齐，kill 确认以 warning 色占据元信息位。subagent 的 `⎿` 改挂在标签列下，与 transcript 块的挂法一致，块间不再空行。视口按任务块滚动，选中块完整可见，挤出的块数写在底边（`↑ N more` / `↓ N more`），不再依赖 Window 跟随光标首行。面板不进 live region，轮次结束标记照常保留自己的尾部空行。Enter 从「关闭面板」改为「打开所选任务的详情页」（命令全文、task id、shell 日志末尾或 subagent 最近动作），这是列表行的主操作；关闭改由 Esc 承担。详情数据来自新增的纯 peek（`peek_task_output_tail`、有界 `recent_actions`），不推进模型的读取进度；任务结束后详情页冻结在最后快照而不自动关闭。由 `test_background_panel.py`、`test_panel_detail.py`、`test_status_chips.py`、`test_task_panel.py`、core 的 peek 测试与 `fullscreen/background-*` 快照覆盖。 |

| D49 | 聊天记录中两处原始数据上屏改为块语法（2026-10-15）。Read 批次的 Ctrl+O 详情此前把每次调用打印成 `Read · {"file_path": …} · ok`，且展开后丢失摘要行；改为摘要行加 `⎿` 清单：工具名对齐，完整目标（展开详情要的是全量信息，不沿用实时浮层为分组而做的「根目录 · 文件名」拆分），计划草稿正文与修订仍保留在详情中（D35 只约束摘要）。后台完成通知 `Background task '<id>' · <命令> · exit N` 改为工具头语法 `Bash · <explanation 或命令> · exit N`，task id 以最淡样式附在行尾、宽度不足时最先省去，多任务行同形。另扫描到 `tools/base.preview_value` 与 `renderers/utility._json_value_summary` 仍会把 `<list len=3>`、`None`、`True` 之类写法带到通用／MCP 工具的参数预览，未在本条处理（**已由 D52 处理**）。由 `test_events_read_only_batch.py`、`test_approval_read_only.py`、`test_renderer_wake_notice.py` 与 `fullscreen/history-read-expanded`、`screens/wake-notice-*` 快照覆盖。 |

| D50 | turn 完成词按 turn 确定（2026-10-15），修订 D8 的实现而保留轮换。完成词由 TURN_FINISHED 事件自身的 `run_id + ts` 哈希选取（`turn.done_word_key`），live（`_end_turn` 取拦截到的同一事件）与 resume/rollback 回放为同一 turn 选同一个词；仅当选中词与上一个标记相同时顺延一个，保留「不连续重复」。不沿用逐 turn 的链式轮换：live 在唤醒在即时整条跳过标记而回放照打，链式选词会让之后每一个词错位，按 turn 独立选取只影响撞词那一处。没有事件可依（无 payload 的兜底路径）时仍用原随机轮换。回放开始时清空「上一个词」。由 `test_done_word.py` 覆盖。 |

| D51 | 回放只走一条渲染路径（2026-10-15）。退役纯 history 回放投影（`ReplayMessage` / `ReplayToolResult` / `print_memory_replay`）：它有自己的样子（`replay ───` 标题、`assistant` 标签、`tool calls:` 行、`provider=… risk=…` 状态行），只在 run 合成不出事件时出现，与正常使用不一致。现在没有录制事件的 run 与裸 history 都合成为事件，经同一套 `on_event_v2` 绘制；什么都合成不出时视图为空。`ReplayView.event_backed` 恒为真，仅为调用方保留。合成事件的运行身份缺失时取 journal 记录的 run，保证超长结果引用仍可展开。Ctrl+O 摘要／详情是读者的模式：resume 与 rollback 替换历史时保留，`/clear` 开始新对话时回到摘要。统一路径暴露出 `urlparse` 遇非法 URL 抛错会中断事件流（live 同样会发生），WebFetch 的域名一律经 `tools.url_domain` 安全解析。由 `test_views_replay_*`、`test_renderer_replay_history.py`、`test_output_details.py`、`test_transcript_session.py`、`test_events_tool_blocks.py` 与 `replay/parity-live-vs-restored`、`replay/memory-replay*` 快照覆盖。**少量持久化补齐 live 独有的记录**：TURN_FINISHED 记下 turn 结束时仍在运行的后台子代理／命令数，回放据此打出与 live 相同的后台从句（旧记录缺字段即不打）；SAFETY_REVIEWED 改为 durable 并带调用身份，语义回放把它紧跟在对应的合成调用之后。审批决策在聊天记录里的痕迹由 `stream/approval_record.apply_approval_decision` 一处产生：live 由审批面板在用户决定时调用；回放没有面板，由调用自己的结局补上——拒绝原因是「用户取消审批」时记 `· canceled`（只读工具同样如此，修订 D35 对取消的降级），尚未被面板认领的审查结论在完成时记 `· dangerous` 等。LLM_RETRYING 在语义回放中按时间透传。不持久化 POLICY_DECIDED：live 对人工批准和自动放行都不留额外记录，回放无需区分二者。由 `test_replay_parity.py`（真实会话 live 与跨进程恢复逐行比较）与 `replay/parity-approval-live-vs-restored` 快照覆盖。 |
| D52 | 参数值预览按 JSON 书写（2026-10-15）。工具参数本是 JSON，通用／MCP 工具的审批详情与调用参数、路径工具的附加参数、JsonParse 的结果值此前却显示 Python 的 `True` / `None` 与 `<list len=3>` / `<dict keys=2>`，字典还会被截在第 120 个字符、断在结构中间。现在统一经 `tools/base.preview_value`：标量写 `true` / `false` / `null` / 数字；扁平的列表或对象在 120 字符内原样内联（`["a", "b"]`）；更长的或含嵌套的（对象数组读起来是一堵括号墙，还会在窄屏折行）折叠为计数占位 `<12 items>` / `<4 keys>`，与长字符串的 `<130 chars>` 同一占位语法、同一 `count_phrase` 词形。JsonParse 的字符串结果仍按正文截断显示。由 `test_tool_renderers_utility_tools.py` 与 `tools/tool-json-parse`、`tools/tool-ask-user-question`、`approval/outside-detail-git-refs` 快照覆盖。 |

**一条已登记、未认领的**：T5「大小写没有统一约定」只收敛了键位名那一半（随 D22
进 `keys.py`）。`DANGEROUS` 全大写、section rule 与状态词小写、工具标签
PascalCase 三者维持现状——它们跨审批面板 / 状态栏 / 工具标签三层，收敛需要一条
「哪类文本用什么大小写」的新裁决。`layout/text.py` 的大小写原语槽位为此留空。

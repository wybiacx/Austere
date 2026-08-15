# TUI 统一重构记录

## 任务说明

`austere/tui/` 当前存在两类互相独立的问题。

外观上：同一个会话里同时运行两套样式系统（Rich `ATELIER_THEME` 与 prompt_toolkit
`PROMPT_STYLE`），两者有同名不同义的 key；调色板声明自己是"所有颜色集中点"，但动画色、
diff 底色、菜单高亮底色和 markdown 的部分继承默认值都在它之外；截断、时长、省略号、
分隔符各有多份实现且行为不一致；同一个字形承担多个语义，同一个语义又有多个字形。

代码上：模块依赖有环（靠函数内 import 掩盖），跨模块导入私有名，事件流状态仍是模块级
可变全局（`TerminalAdapter` 的 docstring 声称这次迁移已经完成，实际只覆盖了 adapter 一个
文件），"头行 + 截断正文 + 省略脚注"这一个块概念有三份实现，间距有三套机制。

本任务把 TUI 收敛为：单一 design token 源、单一实现的视觉原语、单向无环的模块依赖、
以及一致的交互约定。

本文档是重构过程的长期台账。每个阶段都必须记录范围、文件变化、外观差异、验证结果、
实施偏差和遗留风险。记录只陈述仓库中已经确认或实际完成的事实。

## 已确认的问题盘点

以下条目在 2026-08-13 于 `b990ea3f` 逐条核对过源码，部分经实际渲染验证。它们是阶段
划分的输入，不是待办清单本身——阶段范围以「总体阶段」表为准。

### 配色

| 编号 | 问题 | 证据 |
|---|---|---|
| C1 | 两套样式表存在同名不同义 key：`prompt` 在 theme 中是暗灰、在 prompt style 中是亮白；`rule` 两处各定义一次 | `theme.py:43,47` / `prompt.py:107,159` |
| C2 | `toolbar.chip.focused` 复制了 `user_message` 的 `#2a2622` 字面量，注释承认两者同源 | `prompt.py:147` / `theme.py:46` |
| C3 | diff 底色与 highlight 底色是 theme 内联裸 hex，不在 `PALETTE` 中 | `theme.py:46,58-63` |
| C4 | `diff.hunk` 是整个 truecolor 调色板中唯一的 ANSI 具名色，且与 `warning` 角色重叠 | `theme.py:64` |
| C5 | shimmer 端点是裸 RGB 字面量，而同文件的 pulse 端点派生自 `PALETTE["tool"]` | `adapter.py:1607-1608` vs `:1635` |
| C6 | prompt style 混用 truecolor hex 与 `ansiwhite`/`ansiyellow`/`ansibrightblack` | `prompt.py:107-182` |
| C7 | 「进行中」在同一个 `_exec_region` 里有三种颜色：spinner 灰、面板 ● 蓝脉冲、task panel `[>]` 橙 | `adapter.py:147,1595,1644` |
| C8 | `toolbar.spinner`（accent）的唯一消费者是 task panel 字形，不是 spinner；命名与用途脱钩 | `adapter.py:147` / `prompt.py:149` |
| C9 | accent 橙的角色声明为"人类视角"，但被用作 hash 摘要的数据高亮 | `theme.py:4` / `tool_renderers.py:935` |
| C10 | `summary` 标签渲染为 `warning`（琥珀），语义上不是警告 | `renderer.py:111,244` |
| C11 | markdown 主题被压平但压漏：`em`/`link`/`h1..h6` 被设为 default/bold，`s`、`kbd`、`list`、`h7` 保留 rich 默认（含 bright_yellow、cyan）；实测 `*斜体*` 与正文无差异、H1 与 H6 完全相同 | `theme.py:79-98`，实际渲染验证 |
| C12 | 死样式：`toolbar.tool.stderr`（零引用，且其断言的 stderr 着色约定被渲染层明确否定）、`selected`、`approval.hint`、`label.compact`、`code`、`markdown.item.number`。（阶段 2 核实更正：`selected` 与 `markdown.item.number` 有库侧消费者——prompt_toolkit 选区高亮与 rich 有序列表编号——非死样式，不删；见阶段 2 记录） | `prompt.py:124,157` / `theme.py:50,56,78,87` / `events.py:1607-1611` |

### 文本与字形

| 编号 | 问题 | 证据 |
|---|---|---|
| T1 | 省略号两种字符：`_compact_text` 与流式输出注记用 ASCII `...`，其余用 `…`。（阶段 3A 核实更正：ASCII `...` 实为 3 处——另有 `regex_match` 省略脚注（拆包后 `tools/renderers/utility.py:204`）漏计；见阶段 3A 记录） | `tool_renderers.py:1863` / `events.py:1532` |
| T2 | 截断有 5 份实现，3 份按 cell、2 份按字符；wizard 的自定义答案回显走字符版。（阶段 3A 核实更正：单行「截断+省略号」实为 6 份——另有 events 的 `clip` 闭包与 subagent 标签内联截断两处漏网；原清单中 prompt 的 `_clip_cells`+`_clamp_visual_lines` 经核实是「wrap 后钳制 + 无条件尾 `…`」的纵向省略标记，与 `blocks/clamp.py` 两份 Segment 级实现同归 S4 族由阶段 8 合一；另有 3 处无标记硬切（events `_unknown_call_identifier`、adapter `/resume` 摘要、`_preview_value`）不属本义，不动；见阶段 3A 记录） | `tool_renderers.py:1859` / `prompt.py:445,448,606` / `adapter.py:1686` / `renderer.py:546` |
| T3 | 时长有 4 种格式：`1m 27s`、`1234ms`、`12.3s`、`1.2s`；同一次 bash 调用在 transcript 与 spinner 中格式不同 | `layout.py:171` / `tool_renderers.py:687` / `renderer.py:438` / `display.py:534` |
| T4 | `GLYPHS["label_sep"]` 在 `prompt.py`、`input_app.py` 零使用，`adapter.py` 另有约 12 处字面量 `" · "`。（阶段 3A 核实更正：字面量渲染点合计约 42 处——adapter 23、prompt 5、events 6、listings 6、plan 1、banner 跨行拼接 1 组，原估偏低；见阶段 3A 记录） | `adapter.py:118,417,523,677,728,1444,1825,1995` 等 |
| T5 | 大小写无统一约定：工具标签 PascalCase、section rule 与状态词小写、`DANGEROUS` 全大写（直接违反 `layout.py:280` 声明的规则）；首字母大写逻辑实现两遍。（阶段 3 计划期核实（2026-08-13）：本条未被任何阶段认领；用户裁决不纳入阶段 3，`layout/text.py` 的大小写槽位留空，建议由阶段 10 认领——I2 的提示排版（esc/Esc）同属大小写约定，两份不等价的首字母大写实现（`adapter._execution_row` 只改首字符 vs `events._choose_done_word` 的 `str.capitalize()` 连带小写化其余）随其收敛）（阶段 10 认领范围（2026-08-14 用户裁决）：**只认领键位名那一半**——`esc`/`Esc`、`shift+tab`/`Shift+Tab` 随 D22 收进 `keys.py` 单点。`DANGEROUS` 全大写、section rule 与状态词小写、工具标签 PascalCase 三者不动，理由是它们跨审批面板 / 状态栏 / 工具标签三层，与本阶段的交互主题不同族，且需要一条「哪类文本用什么大小写」的新裁决。两份不等价的首字母大写实现在 9C 已消掉一份，剩 `live/animation._execution_row` 一份且 9C 已裁决保留（作用于异质 label 的通用排版规则，不是词条形态），本阶段不再回访） | `adapter.py:1590,1998` / `events.py:983` / `layout.py:280` |
| T6 | 语言混杂：全站英文，仅 ask_user_question wizard 为中文/双语并使用全角标点；同一功能的 non-tty 降级路径中英混排后又转回英文（阶段 11B 关闭：默认目录那 20 条改英文、中文归位 `messages/zh_CN/`（D5/D25），双语并写的三条（`提交 submit` / `下一题 next` / `[{key}]输入你的看法`）各自收成一个词；两处全角标点按 D24 分家——展示侧的 `：` 成为 per-locale 条目，模型侧的 `；`/`自定义：` 成为渲染层固定英文常量） | `prompt.py:523,537,556,602,614` / `adapter.py:628,657,1834` / `tool_renderers.py:1398` |
| T7 | `●` 一符两义：transcript 中表示"块头/状态"，wizard 中表示"当前第几题" | `theme.py:114` / `prompt.py:515` |
| T8 | `_TASK_PANEL_GLYPHS` 声明了 live region 的 ASCII-only 规则并给出理由，但同一 region 的其余五处渲染全部输出 `●`/`⎿`/`›`。（阶段 7 核实更正：违规点实为 6 处 `●`/`⎿`/`›`（2×`›`、3×`⎿`、1×`●`），另有盲文 spinner 帧与 `…` 截断标记同在该区域；规则事实上唯一的遵守者就是面板自身；见阶段 7 记录） | `adapter.py:138-149` vs `:1322,1374,1385,1644,1670,1811` |
| T9 | 死代码：`layout.microlabel()` 全仓零调用（"禁止 UPPERCASE"这条设计规则就写在它的 docstring 里），`display._stream_status_text()` 只被测试引用，`_DEFAULT_STATUS["mode"]` 持续更新但从不渲染 | `layout.py:272` / `display.py:531` / `adapter.py:122` |
| T10 | 英文复数规则有三套并存的写法：条件 `-s`、内联 `{'es' if count != 1}`、括号式 `(s)` / `(es)`；同一份"省略脚注"文案在不同实现里分属两套。（阶段 9B 核实更正：实为 **5 套**——原三套之外另有 if/else 双串（`filesystem.py` 的 `N occurrences` / `1 occurrence`）与一整族**恒复数**约 17 处（`f"{n} chars"` 这类永远带 `s` 的写法，`adapter._tool_count_segments` 的 `1 tools` 就是阶段 1 明确挂账不修的那个）。恒复数在原盘点里没被算作"一套写法"，但它同样是 n=1 时读错的复数规则，且 9C 若原样搬进目录会把错误固化；见阶段 9B 记录）（阶段 9B 关闭：全部计数短语经 `layout/counting.count_phrase`，词形数据入 `messages/en.PLURALS`） | `layout.py:130` / `adapter.py:1470` / `events.py:990` / `tool_renderers.py:571,611,987,1006,1060,1077,1993,2107,2223` |
| T11 | 英文时态作为数据表硬编码在原语层：`_READ_ONLY_TALLY_TENSE` 为每个工具维护现在分词/过去式词对，`read_only_tally_verb` 另有 `Ran`/`Running` 前缀分支。（阶段 9B 关闭：词对入 `messages/en.TENSES`，键从展示标签改为**动作**（`Ran`/`Running` 收编为 `run` 这一条词对，不再是散在代码里的分支）；`layout/counting.py` 只留「标签 → (动作, 名词)」的路由规则） | `layout.py:138-159` |
| T12 | 用户可见字符串全部内联在渲染代码中，无文案目录；启发式统计约 171 处，分布在 9 个文件（阶段 9C 重新精确清点更正：全仓非 docstring 字面量 3760 处，排除标识符表与字典键等后 584 处，判为自然语言的 248 处，实际迁入目录 235 条）（阶段 9C 关闭：全部整句条目入 `messages/en/catalog.py`，渲染层只持有 key，由三条静态守卫守住） | 见「已确认的初始基线」 |

### 交互

| 编号 | 问题 | 证据 |
|---|---|---|
| I1 | 三个列表控件三套导航语义：vim 键（无/`jk`/`hjkl`）、数字快选（有/有/无）、越界（循环/循环/钳位）、`Space`（无绑定/确认勾选/吞掉）。（阶段 10 核实更正：vim 一栏的顺序有误，实测为 `jk`（select）/ `hjkl`（wizard）/ 无（panel），与其余三轴的 select–wizard–panel 顺序一致；其余三轴与实测相符。另有**第四个同轴表面**未被本条列入：状态栏 chip 的 ←/→ 循环（`controls/input_keys._cycle_chip`），它与面板的分组切换读的是同一份 chips 列表，只钳一边会让同一次 ←/→ 在开面板前后表现不同，故一并纳入）（阶段 10 关闭：三个**无文本缓冲**的控件共享 `hjkl` + `1-9` + 钳位，`Space` 只在多选表切换勾选；chip 聚焦态输入框仍活着，字母与数字归输入框，只适用钳位一条） | `prompt.py:193,360` / `input_app.py:711` |
| I2 | 提示文案排版三套：`esc` vs `Esc`、`←/→` vs `←→` vs `↑↓`、`shift+tab` vs `Shift+Tab`。（阶段 10 关闭：D22 统一为 Title case + 裸箭头对，键位名收进 `keys.py` 单点，目录里只剩占位符，由 `test_no_raw_key_spellings_in_the_catalog` 做棘轮） | `renderer.py:57` / `prompt.py:280,623` / `adapter.py:119` |
| I3 | wizard 的自制文本编辑器缺 Home/End、词移动与剪贴板绑定；含换行的粘贴被 `isprintable()` 静默丢弃且无反馈（阶段 11A 关闭：编辑器由 6 条绑定变 20 条，文本模型 `controls/inline_editor.py` 一律问 `Document`（D26）；粘贴改为折成空格并报出改写，剪贴板读取带编辑会话世代号——评审实测过迟到的内容会落进另一道题的答案。阶段 11B 补上图例里的 `paste` 一格） | `prompt.py:704-748`，行为已验证 |
| I4 | banner 常驻提示与实际键位不同步：未提 `Ctrl+V`/`Alt+V`、`↓` 聚焦 chip、面板 `x` kill、`Esc Esc` | `renderer.py:57-61` / `input_app.py:631,747,833` |
| I4 关闭 | 阶段 10（D23）：banner 补 `Alt+V/Ctrl+V paste` 与 `Esc Esc rollback`，`↓` 聚焦 chip 与面板 `x` kill 落在 `/help` 新增的键位节（横幅是精选、`/help` 是全表）。同源由 `keys.KEY_BINDINGS` + `test_key_placeholders_are_bound_on_the_surface_that_shows_them` 承担——但那条守的是「说了没绑」，反方向（绑了没说，也就是 I4 本身）目前仍无自动守卫，见阶段 10 记录的遗留风险 | — |
| I5 | `/messages` 与 `/tools` 显示原始工具名，其余全部显示 curated 名，且屏幕上没有任何标记说明这是 debug 视图。（阶段 10 关闭：D6 裁决保留原始名并在两屏各加一行说明；「其余全部显示 curated 名」这一半本就是有意的，不动） | `renderer.py:114,353` / `layout.py:27` |
| I6 | turn 完成词与流式状态词随机轮换，同一行的其他状态词固定且简短 | `events.py:974` / `display.py:62-70` |

### 结构

| 编号 | 问题 | 证据 |
|---|---|---|
| S1 | `events.py` ↔ `renderer.py` 循环依赖，靠 5 处函数内 import 掩盖 | `renderer.py:144` / `events.py:692,745,798` |
| S2 | `adapter.py` 从三个模块导入私有名 | `adapter.py:75,99-100,104` |
| S3 | `events.py` 保留 8 个模块级可变全局；`adapter.py` docstring 声称的"per-session 状态"迁移只覆盖了 adapter 自身 | `events.py:975,1061-1077` / `adapter.py:3-6` |
| S4 | 「头行 + 截断正文 + 省略脚注」有三份实现，三种预算单位（12 源行 / 4 视觉行 / 6−2 视觉行）与三种脚注文案。（阶段 2B 补充：`_capped_code` 为逃过盘点的第四份「截断+脚注」实现，拆包后与 `_result_block` 同落 `blocks/result.py`，阶段 8 合一范围应含它）（阶段 8A 核实更正：本条实为两层——**装配层**的重复是 4 种写法共 23 处加 `events.py` Segment 级手写的第五种（合计 24 处），值相同、已在 8A 折成 `blocks/result.py` 的 `_block`/`_branch_row`，省略脚注文案 9 处已折成 `layout/counting.py` 的两个函数；**钳制层**的三种预算单位与三套措辞是值差异，另有流式窗口硬切无标记 vs `_ClampedOutput` crop 补 `…` 的行为差异，归 8B；见阶段 8A 记录）（阶段 8B 关闭：钳制层折成 `blocks/clamp.py` 的两个渲染体——`_ClampedOutput` 逐行走无界文本、`_ClampedRenderable` 整体渲染 markdown/Syntax——预算单位统一视觉行（D18）、脚注两族对称且各带精确计数（D19）；`_result_block`/`_capped_code` 的源行截断与流式窗口的自绘钳制一并消亡） | `tool_renderers.py:1944,725` / `events.py:1492` |
| S5 | 间距三套机制：`_transcript_tail` 惰性协议、散落的 `console.print()`、`Padding(...)`（阶段 8A 核实更正：`Padding` 有两种用途——`(0,0,0,N)` 的块内缩进与 `(0,0,1,N)` 的屏级底部空行，前者已随装配合一收进块构造器，后者与 screens/ 的 27 处硬编码 `console.print()` 空行同归 8B；另确认 slash 屏与 banner/notices 完全不参与惰性协议，屏打印后 `_transcript_tail` 不更新，是 8B 要处理的实质问题而非风格问题）（阶段 8B 关闭：屏级首尾空行全部交给惰性协议（D21），`begin_screen`/`end_screen` 是屏的唯一进出口，空 live region 在欠账时补一行让输入框也进协议；间距机制只剩 `_transcript_tail` 一套） | `display.py:414-451` / `renderer.py` 多处 |
| S6 | margin 两套机制：`AustereConsole.print` 自动包 `OutputMargin`，9 处用 `without_output_margin()` 逃出后手动重包带 marker 的版本。（阶段 7 核实更正：9 = 8 处逃逸 + 1 处 adapter 直接构造 `OutputMargin`（审批面板作为「值」被测量/capture/scrollback/决策后重打四用，无逃逸）；8 处逃逸中仅 3 处重包带 marker，5 处为纯顶格；见阶段 7 记录） | `console.py:32-43` / 全仓 9 处 |
| S7 | 三套视觉语法并存：transcript 的 `●`/`│`/`⎿`、slash 屏的 `section_rule` + 表格、`/messages` 的第三套。（阶段 8A 核实更正：`/messages` 与其余 slash 屏共享 `section_rule` 首尾包裹，差异只在行语法（`[i] role  text` 索引前缀 vs key-value 表格/字段行）；transcript 内部另有两种块体形态（`│` 隔空行 vs `⎿` 紧贴，且 `⎿` 有 0/2 两种缩进约定），不在原条目口径内，随 D10 落地在 8B 一并裁量）（阶段 8B 关闭：D10 裁决保留两套语法并把边界写进决策表——transcript 是事件流块语法、slash 屏是查询面板语法；`/messages` 的元数据并轨为 `key=value`，三套行语法收为两套。transcript 内部的 `│`/`⎿` 两形态经 D20 裁决保留，`⎿` 的两种缩进与补白差异消除） | `layout.py:1` / `renderer.py:72-134` |
| S8 | `menu.*` 与 `wizard.*` 两套样式族，对应 key 的值完全相同 | `prompt.py:112-123` |
| S9 | `_format_time` 在两个文件中逐字重复 | `adapter.py:2028` / `renderer.py:581` |
| S10 | 三个文件超出 800 行审查阈值且各自装着多个互不相干的关注点：`tool_renderers.py` 2315（38 个 renderer + diff 算法 + 语言探测表）、`adapter.py` 2110（协议实现 + live region 渲染 + 状态栏 + 动画 + 问答装配）、`events.py` 1703（分发 + 只读批次 + 输出窗口 + 通知 + 路径工具）。`input_app.py` 903 亦超阈值 | 全仓行数统计 |

## 已决定的目标结构

### 文件与目录的取舍

目标结构用**目录表达层，但不是每层都建目录**。取舍规则：

> 目录表达"这一层内部还有多个彼此独立的关注点"；文件表达"这一层本身就是一个关注点"。

不为了整齐而建仪式性目录——`console.py` 142 行、职责单一，包成 `console/` 只是多一层
`__init__.py` 的跳转成本。反过来，`tool_renderers.py` 2315 行里装着 38 个互不相干的
renderer 加上 diff 算法和语言探测表，它必须是目录。

包一律在根 `__init__.py` 保留 facade，与仓库既有约定一致（`austere/core/tools/
implementations/filesystem/` 以 `toolset.py` 作为门面）。调用方的 import 路径不因内部
拆分而变化。

拆分的判据不只是行数。**主判据是"一个文件应当只有一个被读取的理由"**：改 bash 审批面板
的人（或 coding agent）应该只需读一个约 200 行的文件，而不是把整个 renderer 注册表连同
diff 算法一起载入。行数阈值是这条判据的下游指标，不是目的本身。

### 分层与依赖方向

依赖严格自上而下，同层之间不互相 import。

```text
austere/tui/
│
├── theme.py              ① token：颜色、字形、分隔符、省略号的唯一来源
├── keys.py               ① token：键位名的写法与对应绑定的唯一来源（阶段 10 新增）
├── messages/             ① 文案目录：用户可见字符串的唯一来源
│   ├── __init__.py           key 解析、locale 选择、缺 key 回退
│   ├── en/                   默认 locale：catalog.py 条目 + wordforms.py 词形
│   └── zh_CN/                部分翻译的 locale（阶段 11B 新增，只有 catalog.py）
│         ↓
├── console.py            ② Console 构造、margin 与 gutter marker 协议
├── layout/               ② 布局原语与 locale 敏感的格式化器
│   ├── __init__.py           facade
│   ├── rules.py              left_ruled / branch_ruled / section_rule
│   ├── text.py               截断、分隔、大小写（单一实现）
│   ├── counting.py           计数短语、复数、时态（单一实现）
│   └── naming.py             display_tool_name 与显示名映射表
├── markdown/             ② markdown 渲染族
│   ├── __init__.py
│   ├── document.py           CompactMarkdown 及其元素覆盖
│   ├── wrap.py               CJKText 换行
│   └── stream.py             流式块切分
│         ↓
├── blocks/               ③ 块语法原语（跨工具与屏幕共用）
│   ├── __init__.py
│   ├── result.py             头行 + 截断正文 + 省略脚注（S4 合一后的唯一实现）
│   ├── clamp.py              ClampedCommand / ClampedOutput / ClampedRenderable
│   ├── diff.py               review diff 解析、行内强调、渲染
│   └── lang.py               扩展名 → lexer 的探测表
├── tools/                ③ 工具块语法
│   ├── __init__.py           registry facade：register / get_renderer
│   ├── base.py               ToolRenderContext、ToolRenderer 基类与钩子契约
│   └── renderers/
│       ├── filesystem.py     read/find/list/file_info/write/update
│       ├── execution.py      bash/shell + 后台伴生工具
│       ├── git.py
│       ├── web.py
│       ├── plan.py           enter/exit/write/update plan
│       ├── subagent.py       explore、spawn 折叠、完成通知块
│       ├── interaction.py    ask_user_question
│       └── utility.py        calculator/hash/json/regex/date/text/skill/task
├── screens/              ③ 静态屏与回放条目的块打印器
│   ├── __init__.py
│   ├── banner.py             banner 与 help
│   ├── listings.py           messages/tools/runs/stats/summary
│   ├── replay.py             内存回放、回放条目块、用户消息回显
│   └── notices.py            wake notice、info/error 单行
│         ↓
├── stream/               ④ 事件 → 块的编排（原 events.py）
│   ├── __init__.py           dispatch 表与 on_event 入口
│   ├── state.py              EventStreamState：批次、held block、抑制集
│   ├── read_batch.py         只读批次折叠与 2b 摘要
│   ├── tool_output.py        输出窗口累积与提交块
│   ├── notifications.py      后台/子代理/kill 通知块
│   ├── paths.py              展示路径缩短与平台分隔符
│   └── replay.py             事件回放驱动（阶段 9 起先落在 tui/replay.py）
├── display.py            ④ 流式状态协调（职责单一，保持文件）
│         ↓
├── live/                 ⑤ live region 渲染
│   ├── __init__.py           exec_region 组装与懒空行协议
│   ├── tool_tail.py          运行中工具尾巴
│   ├── overlays.py           只读批次 / web 活动浮层
│   ├── panels.py             shell / subagent / task 面板行
│   ├── status_row.py         状态栏与 context gauge
│   └── animation.py          spinner / shimmer / pulse
├── controls/             ⑤ prompt_toolkit 控件
│   ├── __init__.py
│   ├── style.py              PROMPT_STYLE，由 theme.py 派生
│   ├── select.py             选择菜单
│   ├── wizard.py             ask_user_question 向导
│   ├── inline_editor.py      向导自定义答案行的文本模型（阶段 11A 新增）
│   ├── history.py            输入历史与持久化
│   └── input_app.py          常驻输入框与面板导航
├── clipboard.py          ⑤ 剪贴板读取（职责单一，保持文件）
└── adapter.py            ⑥ TerminalAdapter：会话编排、审批流程、协议实现
```

分层编号 ①–⑥ 即依赖方向，⑥ 可以依赖 ①–⑤，反之禁止。同层内部允许 import 但不得成环。

`adapter.py` 在目标结构中只保留**协议实现与流程编排**（`RunEventSink` / `PromptIO` /
`ApprovalUI` 的方法、审批分支、turn 生命周期）。它现在承担的 live region 渲染、状态栏、
动画、问答向导装配全部下沉到 `live/` 与 `controls/`，因此它是唯一一个"变瘦但仍留在根"
的文件——它是这一层的门面，不是容器。

`prompt.py` 目前同时承担"样式表"和"控件"两个职责，导致它既在最底层（被 theme 之外的
所有层引用样式）又在最上层（构造 Application）。目标结构中样式表下沉为 `controls/style.py`
并由 `theme.py` 派生，控件各自成文件。

`keys.py` 是阶段 10 加进本图的一行，原因记录如下：D22 要求键位名只有一个来源，而它
既不能进 `theme.py`（那是颜色与字形）也不能进 `messages/`（键位名是**标识符的展示
形式**而不是句子，判据同 D13 对工具显示名的那条）。它与 `theme.py` 同层同性质——渲染期
按 key 取值、进程启动即确定、只 import stdlib。是文件而不是目录，因为它本身就是一个
关注点（同 `console.py` 的取舍）。提示条目在目录里以 `{esc}` 这样的具名占位符引用它，
与目录既有的 `{ellipsis}` 注入是同一模式。

`messages/` 与 `theme.py` 平级而不是从属：两者都是"渲染期解析的资源"，一个解析外观、
一个解析文本，消费方式相同（按 key 取值），生命周期相同（进程启动时确定，运行期不变）。
把文案塞进 theme 会让"换主题"与"换语言"耦合成一件事。它是目录而非文件，因为每个 locale
是一份独立可替换的条目集，正是"多个彼此独立的关注点"。

**locale 敏感的格式化器留在 `layout/`，不进 `messages/`。** 判据是：文案目录存的是
**值**（可被翻译替换的字符串），格式化器是**规则**（把数字、时长、宽度变成字符串的算法）。
`format_elapsed`、截断、计数短语三者都需要按 locale 分支，但它们的分支逻辑是代码不是
资源——把算法塞进资源文件，翻译者就得写代码。目录只提供规则所需的词形数据（复数形式、
时态词对），规则本身由 `layout/counting.py` 与 `layout/text.py` 按 locale 选择。

本次范围内只预留接口并保持默认 locale 的输出与当前完全一致，不交付第二种语言的完整
翻译（见「重构范围」）。

**修订说明（阶段 12C，2026-08-15）**：上面这棵树是阶段 0 的**目标**，不是终局结构；
与实际落地的出入逐条记在阶段 2B / 9 / 9B / 9C / 9D / 10 / 11 的阶段记录里（`live/
status.py` 而非 `status_row.py`、新增 `live/{view,region,head}.py` 与
`stream/dispatch.py`、`approval.py` 从 adapter 分出、`controls/{input_keys,
completion}.py` 等）。按「记录只写已经发生的事实」，这里不改写它。**现状**——实际
分层、依赖方向、token 层的三个单一来源、i18n 契约，以及 14 条不变量各由哪条
meta-test 守住——以 `doc/tui_contract.md` 为准。

同一次修订澄清一条本文档反复登记过的不符（阶段 9、9D 各记过一次「层级表把
`display` 记在 ④，方向与实际相反」）：`console.py` 与 `display.py` 是**跨层单例
服务**，不参与 ①–⑥ 的编号。真正的边界是反过来的那条，且比原先记的更强——阶段 12A
实测确认 `blocks/`、`tools/`、`layout/`、`markdown/`、`messages/` 对这两个服务
**零依赖**（阶段 9 与 9D 的遗留风险里写的「`blocks/`、`tools/` 都 import
`display`」失实），现由
`test_pure_renderable_packages_do_not_import_the_console_services` 守住。

### 设计不变量

重构完成后以下条目必须全部成立，并由 meta-test 或结构检查守住可自动化的部分。

1. **单一 token 源**：任何颜色、字形、分隔符、省略号只在 token 层定义一次。
   prompt_toolkit 样式表由 token 派生，不并列手写。
2. **无同名不同义**：两套样式表中出现的同名 key 必须指向同一语义。
3. **单一实现**：一个视觉概念（截断、时长、块头、间距、margin）只有一个实现。
4. **依赖单向无环**：不存在为打破环而写的函数内 import。
5. **无跨模块私有名导入**：跨模块使用的名字必须是该模块的公开 API。
6. **状态归属对象**：事件流状态不使用模块级可变全局。
7. **字形规则按区域一致**：live region 与 scrollback 的字形约束各自明确，且该区域内所有
   渲染路径都遵守同一条。
8. **一符一义**：一个字形只承担一个语义。
9. **导航语义共享**：所有列表型控件使用同一套 vim 键、数字快选、越界与 `Space` 约定。
   边界由阶段 10 写明：`hjkl` 与 `1-9` 只落在**没有文本缓冲**的控件上（select、wizard、
   模态任务面板）——状态栏芯片聚焦时输入框仍然可见且持有焦点，字母键与数字键归输入框，
   芯片只适用「越界钳位」这一条。数字的共享规则是「跳到第 N 行并触发该行的主动作」；
   任务面板没有行级主动作（`Enter` 是面板级的关闭，kill 要 `x`×2），故在面板上只落到
   选中。`Space` 只在多选表切换勾选，其余场合不绑定。
10. **文案外置**：用户可见字符串不内联在渲染代码中，一律来自文案目录。渲染层只持有 key。
11. **形态不硬编码**：复数、时态、大小写等语言形态不写死在原语或渲染层。计数短语必须
    经过统一的计数格式化器，不允许出现第二种复数写法。
12. **拼接不产生新语义**：文案的完整句子在目录中成句，不由渲染层拼接片段生成——片段
    在其他语言里的语序可能不同。变量以具名占位符传入。
13. **提示与绑定一致**：常驻提示、菜单提示与实际键位绑定同源，key 名排版遵循同一约定。
    阶段 10 落地形态：键位名只在 `keys.py` 定义一次（`KEY_NAMES` 写法 + `KEY_BINDINGS`
    对应的 prompt_toolkit 按键序列），目录条目只持有占位符；提示里写到的每个键，必须在
    **显示这条提示的那个控件**上真的绑过，`/help` 键位节的左列（不经目录）单独按同一
    规则校验。反方向（绑了没说，也就是 I4 本身）无通用守卫——「哪些绑定值得写进 `/help`」
    是产品判断不是结构事实；只有共享导航约定那两条（`h j k l` / `1-9`）因为没有别的可
    发现处，被单独钉成必须在场。
14. **一个文件一个被读取的理由**：修改任一单一关注点（某个工具的块、状态栏、只读批次、
    某个控件）时，需要读入的文件不超过该关注点本身及其直接依赖。包内文件按关注点命名，
    根 `__init__.py` 只做 facade 与再导出，不放实现。

## 重构范围

范围为 `austere/tui/` 全部 15 个源文件，以及被其读取的 `austere/app/views.py` 视图模型中
纯展示性的字段（只在确有必要时触及，且必须单独记录）。

不在范围内：`austere/core/`、`austere/app/` 的运行时行为，事件 payload 的形状与语义，
`RunEventSink` / `UserInteractionPort` / `AgentSession` 的协议。

### i18n 的范围边界

本次**预留接口，不交付多语言**。具体地：

在范围内：
- 建立文案目录与 locale 解析接口，把 TUI 全部用户可见字符串迁入。
- 把复数、时态等语言形态从原语层与渲染层剥离到目录 + 统一格式化器。
- 默认 locale 的目录内容，其输出与重构前逐字节一致（wizard 现有中文文案按 D5 裁决归属）。
- locale 的读取入口（默认值来源见 D12），以及缺 key 时回退到默认 locale 的行为。

不在范围内：
- 任何第二种语言的完整翻译。目录可以只有默认 locale 一份。
- `austere/core/` 与 `austere/app/` 的字符串。工具描述、prompt、错误消息属于模型上下文
  或运行时协议，与终端展示是两回事，本次不动。
- 双向文本、RTL 布局、按 locale 变化的数字/日期分隔符。

预留接口而不做翻译的理由：文案外置是**纯重构**，可以用快照零差异验收；一旦同时引入
第二种语言，验收就要区分"提取失误"和"翻译差异"，违反本文档的阶段分类约束。

执行顺序采用"先建立验收手段、再清死代码、再收敛实现、最后做外观决策"的策略：

1. 先建立渲染快照基线设施，否则后续任何阶段都无法区分"重构失误"与"有意的外观变更"。
2. 再删除零消费者的死代码与死样式——这批改动外观零差异，是最安全的起点。
3. 再收敛有多份实现的原语（截断、时长、分隔符、token 派生），把"同一个概念多处实现"
   变成"同一个概念一处实现"。
4. 最后执行需要设计裁决的外观统一（色板语义、markdown 主题、字形、交互约定）。

## 重构约束

- 不改变运行时行为：事件处理顺序、块的提交时机、审批流程分支、后台任务与通知路径保持
  不变。外观阶段只改"长什么样"，不改"什么时候出现"。
- 不为适应重构而改变 core / app 的行为或协议。
- 不通过删除、弱化、跳过测试或添加 lint / type suppression 来获得通过结果。测试因外观
  有意变更而需要更新时，必须逐条在阶段记录中说明变更内容与原因。
- **一个阶段不得同时包含"值不变的搬迁"和"值改变的决策"**。混合阶段必须拆分——否则
  快照差异既可能是重构失误也可能是预期变更，验收失去意义。
- 每次只执行一个经过批准的阶段；完成独立验收后再开始下一阶段。
- 需要设计裁决的条目在「待裁决决策」中登记，未裁决前不得在实现阶段顺手决定。
- 新增或改动后的源文件以约 800 行作为审查阈值。超过阈值时必须记录保持内聚而不继续
  拆分的原因。后续阶段不得让已拆分的文件重新长回阈值以上。
- 文件粒度按"一个文件一个被读取的理由"控制，理由是**读取成本**：本仓库的主要修改者是
  coding agent，改一处样式或一个工具块却要载入两千行无关实现，既挤占上下文预算，也把
  无关代码作为噪声引入判断。阈值是这条判据的下游指标，不是目的；一个 300 行但混着三个
  关注点的文件同样要拆。
- 不引入跨渲染调用共享的可变状态；现有的必须在阶段 9 收敛，不得新增。

## 等价性与验收协议

TUI 没有 pytest node ID 那样的天然守恒量，等价性由**渲染快照**建立。

### 阶段分类

每个阶段在总体阶段表中标注类别，类别决定验收标准：

- **纯重构**：快照必须零差异。任何差异都是缺陷。
- **外观变更**：快照差异必须被逐条枚举，且每条都能对应到本阶段的一项已裁决决策。
  无法对应的差异是缺陷。
- **设施**：不改产品源码，只新增测试或工具。

### 阶段开始前

记录：

1. 当前 commit、分支和工作区状态。
2. 本阶段涉及的源文件与行数。
3. 快照基线：在同一 commit 生成的全部场景快照。
4. `tests/tui` 与全仓的 pytest collected item 数。
5. 本阶段依赖的待裁决决策及其裁决结果。

### 阶段完成后

必须确认：

1. 快照差异符合本阶段类别的要求（纯重构零差异；外观变更逐条对应决策）。
2. 本阶段声明要消除的问题盘点条目已全部消除，并在记录中逐条注明。
3. 本阶段声明要建立的设计不变量成立。
4. `uv run pytest tests/tui` 通过。
5. `uv run pytest` 全套通过。
6. `uv run ruff check .` 与 `uv run ruff format --check .` 通过。
7. `git diff` 中没有未记录的 core / app 行为变化。
8. 没有遗留临时脚本、快照产物、调试文件或重复实现。

## 待裁决决策

以下条目影响用户可见的行为或长期约定，必须在其阻塞的阶段开始前明确裁决。裁决结果
写入本节，不覆盖原问题描述。

| 编号 | 决策 | 阻塞阶段 | 状态 |
|---|---|---|---|
| D1 | live tail 中 stderr 是否着色（删 `toolbar.tool.stderr`，还是恢复渲染层的区分） | 2 / 5 | 已裁决（2026-08-13）：删除 key，stderr 不单独着色，认可渲染层统一渲染现状；阶段 5 不再回访 |
| D2 | markdown 标题 h1–h6 是否恢复层级差异 | 6 | 已裁决（2026-08-14）：两级口径——h1 = bold underline（章级），h2–h6 维持 bold 同貌（节级）；不引入颜色阶梯，未选语法前缀显层级方案 |
| D3 | `*斜体*` 与链接是否恢复可辨识样式 | 6 | 已裁决（2026-08-14）：只恢复链接——链接文字（hyperlinks=True 下活 key 是 `markdown.link_url`）加 underline；`*斜体*` 维持与正文同貌（CJK 斜体在终端字体下不可靠），em 维度以「裁决保留压平」关闭 |
| D4 | live region 字形规则：全 ASCII，还是全 Unicode 并放弃 `_TASK_PANEL_GLYPHS` 的理由 | 7 | 已裁决（2026-08-14）：全 Unicode——废除 ASCII-only 规则（同一多行区域的 `●`/`⎿`/`›`/盲文 spinner 已长期稳定运行，规则事实已死，唯一遵守者是面板自身）；任务面板并轨 transcript 的 turn-marker 词汇（`✓`=done、`◐`=running 语义并轨「进行中」、`○` 新增 pending token）；legacy Win32 PowerShell fallback 字体的宽度误判风险随裁决被接受 |
| D5 | 默认 locale 是什么；wizard 现有中文文案是并入默认 locale、还是作为 `zh-CN` 的首批条目而默认 locale 补英文 | 9C / 11 | 已裁决（2026-08-14）：默认 locale = `en`；wizard 现有中文条目**逐字节**先入 `en.MESSAGES`（键 `controls.wizard.*`，目录内标注「本批为中文，阶段 11 归位」）。理由：9C 是纯重构，只有这条路能让快照零差异成立——把中文搬进 `zh-CN` 并给 `en` 补英文会当场改变输出，那是值改变的决策，必须归阶段 11（外观变更），T6 随之在那里关闭 |
| D6 | `/messages` 与 `/tools` 是否继续显示原始工具名；若是，如何在屏幕上标明这是 debug 视图 | 10 | 已裁决（2026-08-14）：保留原始名 + 屏级标记——两屏在 section rule 之后各加一行 muted 说明（`screens.listing.raw_tool_names`）。理由：`/tools` 列的是注册表，原始名就是工具身份（MCP 配置、模型看到的名字、审批标题与审计记录都是它，curated 表只是终端显示层的转换）；`/messages` 的 `name=` 已是 D10 的 key=value 字段。9C 留下的那个事实（种类名与角色名按「与 `item.role` 同词汇」被排除在目录外）与本裁决对齐，无须再动 |
| D7 | 列表导航越界：统一为循环还是统一为钳位 | 10 | 已裁决（2026-08-14）：**统一钳位**。理由：审批菜单的首尾常是「批准」与「取消」，环绕过去正是最危险的相邻；面板既有的钳位理由（任务完成时行自己漂移，边缘按键会跳到远端）已成文且具体。落在四个表面——select 页内、wizard 的行与题步、面板的行与分组、状态栏芯片 |
| D22 | 键位名的排版约定（`esc` vs `Esc`、`shift+tab` vs `Shift+Tab`、`←/→` vs `←→` vs `↑↓`） | 10 | 已裁决（2026-08-14）：Title case + `+` 连接修饰键 + 裸箭头对——`Esc` / `Enter` / `Ctrl+J` / `Shift+Tab` / `Alt+V`、`↑↓` / `←→`。与 `/help` 左列既有写法一致，那一列按 9C 是标识符不进目录，选它就不必连带改。键位名住 `keys.py`（新建的 token 模块），目录条目以具名占位符引用（同 `{ellipsis}` 的既有模式），由 `messages.hint()` 注入 |
| D23 | 常驻提示与实际键位绑定怎么同源（I4 的四个漏项：`Ctrl+V` 粘贴、`↓` 聚焦 chip、面板 `x` kill、`Esc Esc`） | 10 | 已裁决（2026-08-14）：单一键位表 + `/help` 列全。banner 保持精选一行并补 `Alt+V/Ctrl+V paste` 与 `Esc Esc rollback`；`/help` 拆「命令」「键位」两节，命令节不再混键位。**「列全」的口径**（2026-08-15 复审修补时写明）：键位节覆盖常驻输入框的全部绑定，加上三个列表控件**共享的**导航约定（`h j k l`、`1-9`）；模态控件自己的确认/取消键由它们各自的图例说明，不在这一节重复。同源由 `keys.KEY_BINDINGS` 与两条结构守卫承担——提示里写到的键必须在显示它的那个控件上真的绑过，`/help` 左列的每个键位名同样按输入框的真实绑定校验 |
| D8 | turn 完成词与流式状态词的随机轮换是否保留 | 5 | 已裁决（2026-08-14）：保留轮换，登记为有意设计，I6 以「保留」关闭；events/display 两套避重复实现的统一归阶段 9 |
| D9 | accent 橙的角色边界：是否允许用作数据高亮 | 5 | 已裁决（2026-08-14）：禁止。accent 收紧为「人类视角 + 非交互静态标记」（横幅、/help key 列、user/artifact 标签、排队输入标记、输入框选区），数据一律 body；hash 摘要随裁决改 body |
| D10 | slash 屏与 `/messages` 是否并入 transcript 的块语法 | 8B（阶段 8 拆分后由 8A 让出，8A 是纯重构、不触屏语法） | 已裁决（2026-08-14）：不并入——transcript 是事件流（一块=一次行为，`●` 标一个事件），slash 屏是按需查询的面板（无事件、无时间序），两类屏性质不同，保留两套语法并把边界写进台账与不变量 7 的同族条款；`/messages` 的 `[i] role  text` 索引前缀行并轨 slash 屏的字段行语法，S7 以「三→二 + 边界成文」在 8B 关闭 |
| D10 落地形态 | `/messages` 行语法怎么并轨 | 8B | 已裁决（2026-08-14）：元数据一律 `key=value`（`tool read_file` → `tool  name=read_file`；`assistant → tools  ['read_file', 'grep']` → `assistant  tools=read_file,grep`，去 Python repr），序号前缀 `[i]` 作为列表语法保留 |
| D11 | 文案目录的承载形式：模块内常量表 / 数据类 / JSON 资源 / `gettext`。影响是否引入外部依赖与提取工具链 | 9C | 已裁决（2026-08-14，9D 计划期补齐剩余半问）：文案条目与词形数据**同形**——`en.py` 增 `MESSAGES: dict[str, str]`，`messages/__init__` 增 `text(key, *, locale=None, **params)` 访问器，具名占位符、缺 key 回退默认 locale。不换 JSON/gettext（理由见下）。原部分预定（2026-08-14，阶段 9B）：D14 的词形数据必须在 9B 就有家，用户裁决把它落在新建的 `austere/tui/messages/`，形式是**模块内常量表**（`en.PLURALS` / `en.TENSES` + `plural_category`）。理由：本仓发 Cython wheel，JSON 资源要走 package-data、gettext 要编 `.mo`，两者都与既有构建链路相冲。9C 只剩「用户可见文案条目是否与词形数据同形」这半个问题——若届时仍想换 JSON/gettext，成本已明显高于 9B 之前 |
| D12 | locale 的来源：`~/.austere/setting.json` 的运行期 knob、CLI flag，还是系统探测。仓库已废除参数类环境变量，`LANG` 探测需单独裁决是否属于例外 | 9C | 已裁决（2026-08-14）：来源定为 `~/.austere/setting.json` 的运行期 knob（不开 `LANG` 例外、不加 CLI flag），但**本次不接线**——接线要改 `app/config.py` 与 `cli.py`，越出 9C 自己声明的「不改 core/app 行为」范围边界，且本次不交付第二种语言、接了也无处验证。`resolve_locale(None)` 仍恒返回默认，来源确定后只改这一处 |
| D13 | 工具显示名（`Read`/`Bash`/`GitLog`）是否可翻译。它们同时喂给审批标题、安全审查与审计记录，翻译会让审计记录随 locale 变化 | 9C | 已裁决（2026-08-14）：**不可翻译**，留在 `layout/naming.py` 不进目录。它们是工具**标识符的展示形式**（大驼峰写法），不是句子；同一批名字喂审批标题、安全审查与审计记录，翻译会让审计记录随 locale 变化。9C 的「渲染层不再持有用户可见字面量」对这张表明确例外 |
| D14 | 复数与时态的承载方式：ICU MessageFormat 风格的完整规则，还是"单数/复数两栏 + 计数格式化器"的简化方案。后者不覆盖俄语等多复数形式语言 | 9B | 已裁决（2026-08-14）：CLDR 类别键 + per-locale 规则函数——目录条目写成 `{"one": …, "other": …}`，每个 locale 模块自带 `plural_category(n)`。不引入 babel/ICU 解析器（本仓发 Cython wheel，多一个运行期依赖要进打包链路，且本次不交付第二种语言、能力当下无处验证），但数据形状与 CLDR 兼容：将来加俄语只需该 locale 补 `few`/`many` 键并换自己的规则函数，**调用点一行不动**。这一条正是为化解阶段 0 登记的「简化方案一旦选定，后续要支持多复数形式语言需要重做全部计数短语的调用点」而选的中间路线；前例是 gettext 的 `Plural-Forms:` 头本身就是翻译者提供的规则表达式 |
| D15 | 截断与省略号的统一形态：省略号字符归一（`…` vs ASCII `...`）；单行截断单一实现的计数单位 | 3B | 已裁决（2026-08-13）：统一为 `…`，入 `GLYPHS["ellipsis"]` 作唯一定义点（token 由 3A 建立）；单行截断单一实现按 cell 计数，落 `layout/text.py`。若阶段 7（D4）裁决 live region 全 ASCII，届时经 token 单点调整（阶段 7 已裁决 D4 全 Unicode，该预案不触发） |
| D16 | 时长格式的单一策略：3 种实现（turn 级 `1m 27s`、裸 `{ms}ms` 脚注、/stats 的 `_format_duration_ms`）折成一个格式化器 | 3B | 已裁决（2026-08-13）：整秒制——`0 → 0s`；`<1s → Nms`；`<60s → Ns`；`≥60s → Nm Ns`。turn 级表面（spinner/turn 标记/subagent 成本）按整秒喂入保持现状粒度；策略差异体现在工具脚注（`1234ms→1s`）与 /stats |
| D17 | prompt_toolkit 具名 ANSI 色（`ansiwhite`/`ansiyellow`/`ansibrightblack`，阶段 4 原值收进 `PALETTE` 的 `control_*` token）是否统一为 truecolor。登记背景：阶段 4 是纯重构、不可动值，token 化后色板并存两套颜色词汇（truecolor hex 与终端调色板具名色），后者的实际颜色随终端主题浮动、rich 不可解析 | 5 | 已裁决（2026-08-14）：统一 truecolor——control_bright→#eae4d6、control_completion_accent→#dcb870、control_ghost→#6a655d（与 shimmer_peak/warning/subtle 同值不同角色，token 独立保留） |
| D18 | 钳制预算的单位与数字（源行 vs 视觉行；12/10/4/5/2 是否统一） | 8B | 已裁决（2026-08-14）：统一视觉行，数字各自保留——源行预算拦不住单行 1000 字符撑开的块（`_ClampedOutput`/`_ClampedMarkdown` 早已论证），各表面的预算值是它们自己的取舍，不在本次收敛 |
| D19 | 省略脚注的措辞（三套：`… N more line(s)` / `… N earlier line(s) omitted` / 无计数的 `… earlier output omitted`） | 8B | 已裁决（2026-08-14）：两族按方向对称并各自带精确计数——下方省略 `… N more line(s)`、上方省略 `… N earlier line(s) omitted`；无计数变体消亡（流式窗口的 `window.omitted` 一直在精确累加滚动丢弃的行数，只是在渲染处被布尔化） |
| D20 | 块体形态与缩进（`│` vs `⎿` 两形态；`⎿` 的 0/2 两种缩进；补不补行尾空白） | 8B | 已裁决（2026-08-14）：`⎿` 统一 2 列缩进 + 统一不补行尾空白；`│` 与 `⎿` 两形态保留——前者是附属于块的结构体（参数表/diff/写入预览），后者是从头行长出来的输出，语义不同不并轨 |
| D21 | 屏级间距归属（屏自带首尾空行 vs 惰性协议） | 8B | 已裁决（2026-08-14）：全交惰性协议——屏前按欠账补、屏尾只记账不打空行；「空 live region + 输入框」纳入协议（无内容但欠账时补一行空），屏与输入框的空隙由协议而非屏自己提供 |
| D24 | wizard 答案文本（`answer_text` 的自定义前缀与 `；` 连接符）是否随 locale 变；展示侧的全角冒号（`tools/renderers/interaction.py`）归哪里 | 11B | 已裁决（2026-08-15）：**两处分家**。`answer_text` 拼出的串同时进工具结果喂模型并被持久化，同 D13 对审计记录的顾虑——自定义前缀与连接符移出目录成为渲染层固定英文常量（`custom: ` / `; `）并进 `_ALLOWED_NON_MESSAGE_TEXT`（同既有的 `user question canceled`）。`interaction.py` 的 `：` 相反，它纯粹是屏上排版，进目录成为 per-locale 条目。这一条同时了结 9C 记录的那两处全角标点挂账 |
| D25 | `zh-CN` 是否真的建包（D12 的 locale 来源仍未接线，建出来暂时没人能选中它） | 11B | 已裁决（2026-08-15）：**建**。`messages/zh_CN/` 收 wizard 中文批次，成为第一份「只翻了一半」的真实 locale；结构守卫同时扩展到非默认 locale（键必须是 `en` 的子集、模板可渲染、不得出现裸键位写法）。理由：9C 登记的遗留风险正是「接口在只有一份目录的条件下被设计成事实上的常量表」，一份真实的部分 locale 是唯一能证伪它的东西 |
| D27 | `AustereConsole` 是否解析 rich markup（阶段 10 登记的「`/help` 左列方括号被当 markup 吃掉」是它的症状） | 12B | 已裁决（2026-08-15）：**关闭**——`create_console()` 增 `markup=False`，`layout/rules.py` 的 `Text.from_markup(body) if "[" in body` 启发式一并删除。理由：这个 console 打出去的每个裸 `str` 都是**数据**（命令写法、路径、工具参数、模型输出），而 rich 的默认行为是把 `[...]` 读成样式标记；全仓 `austere/tui/` 零处有意的 markup 字符串（grep 确认无 `[bold]` / `[/]` 一类），所以这项功能只会吃掉内容。取 console 单点而不是阶段 10 设想的窄修法（让 `key_value_lines` 走 `Text(key)`）：那只堵一个原语，`/stats`、`/runs` 的字段值与工具参数值同样在裸 `str` 路径上。不影响 `Text.from_markup` 与 `Syntax`——前者是显式调用，后者不经 markup |
| D26 | wizard 内联编辑器的能力口径与多行粘贴行为 | 11A | 已裁决（2026-08-15）：**Document 建模 + 显式绑定**——保留 `FormattedTextControl` 渲染，把「光标该跳到哪、一次删除吃掉哪一段」交给 prompt_toolkit 的 `Document`（纯函数、不需要 app），词边界不写第二份实现。不改真 `Buffer` + `BufferControl`（能白拿整张 emacs 默认表，但要把自定义行拆成独立 Window，滚动锚点、行数记账与吞噬层全部重做，渲染必然改）。**多行粘贴折成空格 + 提示一行**：自定义答案是单行字段，折叠不丢内容也不破布局，而改写过就必须说出来——静默改写与原本那个静默丢弃是同一类沉默 |

## 已确认的初始基线

以下数据记录于 2026-08-13，描述分析环境；每个阶段开始时必须重新生成自己的基线。

- 分支：`feat/sub_agent`，提交 `b990ea3f`，工作区干净。
- `austere/tui/`：15 个源文件，10790 行。超过 800 行审查阈值的有 3 个：
  `tool_renderers.py` 2315、`adapter.py` 2110、`events.py` 1703。
- `tests/tui/`：52 个测试文件，12580 行，690 个 pytest items。
- 全仓 pytest 收集结果：2562 个 items。
- 用户可见字符串字面量启发式统计约 171 处，分布：`tool_renderers.py` 48、`adapter.py` 40、
  `events.py` 27、`renderer.py` 24、`prompt.py` 22、`layout.py` 5、`display.py` 2、
  `input_app.py` 2、`clipboard.py` 1。统计基于 `Text(...)` / `.append(...)` /
  `("class:...", "...")` / 菜单 label 元组四类模式，含少量误报，阶段 9C 开始前必须重新
  精确清点。
- 复数写法三套：条件 `-s`（3 处）、内联 `{'es' if count != 1}`（2 处）、括号式 `(s)` /
  `(es)`（7 处）。时态词对表 `_READ_ONLY_TALLY_TENSE` 覆盖 5 个工具，另有 `Ran`/`Running`
  前缀分支。
- 尚未建立渲染快照设施与文案目录；本阶段未修改任何源文件。

## 总体阶段

状态只使用：`待规划`、`待开始`、`进行中`、`受阻`、`已完成`。

| 阶段 | 范围 | 类别 | 状态 | 完成条件摘要 |
|---:|---|---|---|---|
| 0 | 问题盘点、目标分层、设计不变量与本台账 | 设施 | 已完成 | 问题条目、目标结构、不变量和记录模板明确 |
| 1 | 渲染快照基线设施：覆盖 transcript 块、slash 屏、审批面板、live region、markdown 的固定场景集 | 设施 | 已完成 | 场景集可复现生成快照，全套与 Ruff 通过 |
| 2 | 死代码与死样式清零（C12、T9 的零消费者部分） | 纯重构 | 已完成 | 快照零差异；清单内符号全仓零引用 |
| 2B | 无状态层物理分解：`tool_renderers.py` → `tools/` + `blocks/`、`markdown*.py` → `markdown/`、`renderer.py` → `screens/`、`layout.py` → `layout/`（S10 的无状态部分） | 纯重构 | 已完成 | 快照零差异；facade 保持既有 import 路径；本阶段目标文件均低于阈值 |
| 3A | 文本原语收敛（纯重构段）：建 `layout/text.py`（cell 截断单一实现 + `LABEL_SEP` 派生点 + `ellipsis` token），同值折并与 T4 分隔符路由（T1–T4 的值不变部分），截断签名预留 locale 形参 | 纯重构 | 已完成 | 快照零差异；分隔符与省略号只剩单一定义/派生点 |
| 3B | 文本原语收敛（外观段）：字符计数翻转为 cell、省略号统一 `…`、时长单一策略（T1–T3 其余部分；D15、D16），时长格式化器预留 locale 形参 | 外观变更 | 已完成 | 单行截断/时长各只剩一份实现；差异逐条对应决策 |
| 4 | design token 层重建：PALETTE 覆盖全部颜色，样式表迁出为 `controls/style.py` 并由 token 派生，消除同名不同义（C1–C3、C5、C6、S8） | 纯重构 | 已完成 | 快照零差异；两套样式表无同名不同义 key |
| 5 | 语义色板归一：accent / warning / tool 的角色与用法对齐（C4、C7–C10、D1、D8、D9） | 外观变更 | 已完成 | "进行中"单一颜色；差异逐条对应决策 |
| 6 | markdown 主题闭合：层级、强调、链接、rich 遗留默认（C11、D2、D3） | 外观变更 | 已完成 | 无未覆盖的 rich 默认样式泄漏；差异逐条对应 |
| 7 | 字形与 gutter 语法统一：ASCII 规则裁决、一符一义、marker 提升为 margin 一等参数（T7、T8、S6、D4） | 外观变更 | 已完成 | `without_output_margin` + 手动重包的 9 处清零 |
| 8A | 块装配层合一：头行/连接符/块内空行/缩进/省略脚注收进 `blocks/result.py` 的单一构造器与 `layout/counting.py` 的单一文案点（S4 结构段、S5 块内间距段） | 纯重构 | 已完成 | 快照零差异；装配写法与脚注生成各只剩一处 |
| 8B | 块语法值收敛：钳制预算单位与脚注措辞统一、屏级空行并入惰性协议、slash 屏语法归属落地（S4 值段、S5 屏级段、S7、D10、D18–D21） | 外观变更 | 已完成 | 钳制实现→一份；间距只剩惰性协议；差异逐条对应决策 |
| 9 | 事件流状态对象化、破环、私有名提升为公开 API（S1–S3） | 纯重构 | 已完成 | 快照零差异；模块级可变全局清零，无函数内 import 破环 |
| 9B | 计数与时态格式化器统一：三套复数写法折成一个计数格式化器，时态表移出原语层（T10、T11、D14） | 外观变更 | 已完成 | 全仓只剩一种复数写法；差异逐条对应决策 |
| 9D | 有状态层物理分解：`events.py` → `stream/`、`adapter.py` 的渲染职责 → `live/`、`prompt.py` 与 `input_app.py` → `controls/`（S10 其余部分） | 纯重构，可能需按包拆分 | 已完成 | 快照零差异；`adapter.py` 只剩协议实现与流程编排 |
| 9C | 文案目录与 locale 解析接口，全部用户可见字符串迁入（T12、D5、D11–D13） | 纯重构，可能需按模块拆分 | 已完成 | 快照零差异；渲染层不再持有用户可见字面量 |
| 10 | 交互约定统一：导航语义、提示文案排版、常驻提示与键位同步（I1、I2、I4、I5、D6、D7、D22、D23、T5 的键位名部分） | 外观变更 | 已完成 | 三个控件共享同一导航约定；提示与绑定一致；文案改动落在目录上 |
| 11A | wizard 编辑器能力补齐与字形 token 化（I3；D26 的能力段） | 纯重构（含零快照差异的行为扩展） | 已完成 | 快照零差异；编辑器能力清单逐条可测 |
| 11B | wizard 文案归位（T6、D5、D24、D25）：默认目录补英文、中文入 `zh-CN`、全角标点各归其位 | 外观变更 | 已完成 | 差异逐条对应决策；渲染层不再有随语言变的标点 |
| 12A | 补齐不变量的 meta-test（不变量 1 颜色与字形、3 装配/时长/服务层、8 重复值登记、9 边界条款、14 行数棘轮），以及为让「块装配单点」成为绝对断言而做的零差异折并 | 设施 + 纯重构 | 已完成 | 快照零差异；新守卫逐条红测 |
| 12B | 已登记缺陷收尾：rich markup 吞方括号（D27） | 外观变更 | 已完成 | 差异逐条对应 D27 |
| 12C | 结构契约与文档收尾：新建 `doc/tui_contract.md`，修订 AGENTS.md / v2_architecture.md / v2_current_structure.md / frontend_integration.md，台账收尾 | 设施 | 已完成 | TUI 与 i18n 契约有常驻去处并进 References |

阶段边界可以在后续计划中细化，但任何调整都必须追加记录原因，不能覆盖已经发生的历史。

阶段 12 在其计划期（2026-08-15）拆为 12A / 12B / 12C 三行，原因记录如下：计划期摸底
发现原范围里混着三种类别。补 meta-test 是设施，但**其中一条写不成绝对断言**——
`layout/rules.py` 的 `labeled_block` 是 head+body 语法的第二份实现（住在比
`blocks/` 更低的层，3 处调用），`approval.py` 两处手写了 `blocks/result.py` 的
`form="rule"` / `form="bare"` 形状；不先把它们折进唯一构造点，「块装配单点」这条
守卫开局就要带一张三条的豁免表，那不是守住不变量而是记录它不成立。折并是值不变的
搬迁，与设施同为零快照差异，因此并进 12A。用户裁决允许顺手修已登记的小缺陷，而
阶段 10 登记的「`/help` 左列方括号被 rich 当 markup 吃掉」会改画面，按「一个阶段
不得同时包含搬迁与决策」的约束（3A/3B、8A/8B、11A/11B 先例）必须单开一行，是 12B。
文档收尾放在最后（12C），是为了让契约文档描述终局而不是中途状态。原第 12 行的范围
与完成条件被这三行覆盖，文字未被删改。

阶段 8 在阶段 0 就被标为「需拆分」，原因记录如下：块原语合一（把三份实现折成一份、
保持各自现有预算与文案）是值不变的搬迁，而间距协议统一与 slash 屏语法归属会改变可见
输出。按「一个阶段不得同时包含搬迁与决策」的约束，它必须在其计划期拆为 8A / 8B，具体
边界由该阶段的计划确定。

阶段 8 在其计划期（2026-08-14）按上述约束拆为 8A / 8B 两行，边界与阶段 0 的设想有一处
出入，原因记录如下：计划期摸底发现「三份实现」这个说法混了两层——**装配层**（头行、
`│`/`⎿`/无 连接符、块内空行、缩进）与**钳制层**（预算单位与省略脚注措辞）。装配层的重复
远不止三份：4 种写法共 23 处，外加 `events.py` 在 Segment 层手写的第五种，而它们的值完全
相同，折成一个构造器是逐字节等价的搬迁。钳制层则相反：预算单位是 12 源行 / 4 视觉行 /
6−2 视觉行三种，脚注措辞三套，且流式输出窗口在预算切断处硬切无标记而 `_ClampedOutput`
会 crop 补 `…`——合一必然改值。因此 8A 只取装配层（含脚注文案的生成点合一，措辞不动），
8B 取钳制层的值统一、屏级间距与 slash 屏语法归属。同一计划期的实测还确认了一条约束：
`Padding(branch_ruled(x), (0,0,0,2))` 会把每行补空格到右边界，而 events 的手写版不补，
两者只差行尾空白——8A 因此只能把两条缩进路线收进同一构造点并以 `fill` 参数保留，二选一
归 8B。阶段 9 及以后的编号和范围不变。

阶段 2B、9D 是在阶段 0 期间因引入文件粒度判据（不变量 14）而新增的两行，物理分解被拆成
前后两段而不是一次做完，原因记录如下：**`events.py` 在其 8 个模块级可变全局被收进状态
对象之前不能拆包**——拆了只会把进程级全局变成跨模块全局，比一个大文件更糟：状态的读写点
从一个文件散到六个，且包内任一模块 import 另一模块时全局的初始化顺序开始有意义。因此
`events.py` → `stream/` 必须排在阶段 9 之后，落在 9D。反过来，`tool_renderers.py`、
`markdown*.py`、`renderer.py`、`layout.py` 没有跨调用的可变状态（`_REGISTRY` 是导入期
一次性填充的注册表，性质不同），可以立即拆，因此排在阶段 2B——越早拆，后续阶段 3–8 就
越是在小文件上作业，这正是引入该判据的目的。`adapter.py` 与 `controls/` 一并放在 9D，
是因为其渲染职责下沉需要先引入视图结构体（现有行构建方法直接读 `self`），与阶段 9 的
私有名提升是同一批改动。唯一的例外是 `controls/style.py`：它由阶段 4 在迁移样式表时就地
创建，9D 只是把控件文件补进同一个包。阶段 3–12 的编号和范围不变。

阶段 9B、9C 是在阶段 0 期间因追加 i18n 接口预留需求而新增的两行，原因记录如下：文案
外置是跨全部渲染文件的横切改动，不能作为阶段 11 的一部分处理——阶段 11 的原范围只是
wizard 一个控件。两行分开而不是合并为一个阶段，是因为它们类别不同：9B 统一复数写法会
改变可见输出（`(s)` 与真复数二选一），9C 把字面量搬进目录必须逐字节不变，合并会违反
「一个阶段不得同时包含搬迁与决策」。9C 标记为「可能需按模块拆分」，因为启发式统计的
171 处字面量集中在 `tool_renderers.py`(48)、`adapter.py`(40)、`events.py`(27)、
`renderer.py`(24)、`prompt.py`(22)，单阶段覆盖五个大文件会削弱回归定位能力，实际边界
由该阶段的计划确定。两行插在阶段 9 之后、10 之前，使阶段 10、11 的文案改动直接落在
目录上而不是先改代码再搬迁。阶段 10–12 的编号和范围不变。

阶段 9C 与 9D 的先后在 9B 的计划期（2026-08-14）经用户裁决对调，表中两行随之换位，
原因记录如下：两者同为纯重构、互不构成前置（9D 搬的是整函数，不关心字面量；9C 搬的是
字面量，不关心函数住哪），因此顺序可选。选 9D 在前是因为它直接消解 9C 自己的那条顾虑
——本表原注「9C 可能需按模块拆分，因为 171 处字面量集中在 `adapter.py`(40)、
`events.py`(27)、`prompt.py`(22) 等五个大文件，单阶段覆盖五个大文件会削弱回归定位
能力」。9D 之后这五个文件已拆成约 20 个小文件，9C 可以按包一包一 commit，作业面与回归
定位同时改善；文案 key 的命名空间也直接按最终模块布局组织，不必先按旧布局起名再随 9D
改一遍。原表的两行文字与完成条件均未改动，只调换了顺序。阶段 10–12 的编号和范围不变。

阶段 3 排在阶段 4 之前而不是相反，原因记录如下：截断与时长的多份实现分布在四个文件，
其中两份（`prompt._clip`、`tool_renderers._compact_text`）按字符计数，收敛时必然改变
输出宽度。先把它们折成一份，阶段 4 的 token 派生才能在"输出已稳定"的前提下要求快照
零差异；反过来做，阶段 4 的零差异要求会被阶段 3 的宽度变化污染。

阶段 11 在其计划期（2026-08-15）拆为 11A/11B 两行，原因记录如下：它按原范围是混合
阶段——字形 token 化（`☑ ☐ ◉ ▌ ⚠` 进 `GLYPHS`，值一字不改）是搬迁，而 wizard 文案
改英文是决策。按「一个阶段不得同时包含搬迁与决策」的约束、沿 3A/3B 与 8A/8B 的先例
拆分：11A 取字形 token 化与编辑器能力，11B 取全部文案与标点的值改变。编辑器能力
（I3）归 11A 而不是 11B，是因为它改的是「按下去发生什么」而不是画面——快照零差异，
与阶段 10 的 I1/D7 同性质，验收落在用例上。原表第 11 行的范围与完成条件被这两行覆盖，
文字未被删改，只拆成两条并各自标注类别。阶段 12 的编号和范围不变。

阶段 3 在其计划期（2026-08-13）拆分为 3A/3B 两行，原因记录如下：计划期摸底确认原
阶段 3 是混合阶段——T4 分隔符路由（token 与字面量同值，路由零外观差异）与同值截断
实现的折并是值不变搬迁，而字符计数翻转 cell、省略号归一、时长单一策略是值改变决策。
按「一个阶段不得同时包含搬迁与决策」的约束（阶段 8 先例）经用户裁决拆分：3A 承担
纯重构段并建立 `layout/text.py`，3B 承担全部外观差异且逐条对应 D15/D16。阶段 4 及
以后的编号和范围不变。

## 阶段记录

### 阶段 0：问题盘点、目标分层与重构规则

- 日期：2026-08-13。
- 状态：已完成。
- 范围：通读 `austere/tui/` 全部 15 个源文件，核对样式定义与实际消费、字形与文案约定、
  控件键位绑定、模块依赖方向；确定目标分层、设计不变量与阶段划分。未修改任何源文件。
- 执行基线：提交 `b990ea3f`，分支 `feat/sub_agent`，开始与结束时工作区均干净。
- 修改文件：新增本重构记录。
- 已确认决策：
  - 样式表下沉：prompt_toolkit 样式表由 token 层派生，`prompt.py` 只保留控件职责。
  - 等价性由渲染快照建立，阶段按「纯重构 / 外观变更 / 设施」分类验收。
  - 一个阶段不得同时包含值不变的搬迁与值改变的决策。
  - 需要设计裁决的条目集中登记在「待裁决决策」，未裁决前实现阶段不得顺手决定。
  - 预留 i18n 接口：文案目录与 token 平级，locale 敏感的格式化器留在原语层（目录存值、
    代码存规则）。本次只做接口与默认 locale，不交付第二种语言的翻译。
  - 分层用目录表达，但只在"一层内部有多个独立关注点"时建目录；包一律保留根 facade，
    调用方 import 路径不因内部拆分而变化。
  - 文件粒度的主判据是"一个文件只有一个被读取的理由"，理由是 coding agent 的读取成本；
    800 行是下游指标而非目的。
- 验证方法与结果：
  - 样式 key 的定义/消费差集经脚本比对，确认 6 个零引用样式 key。
  - `microlabel`、`_stream_status_text`、`_DEFAULT_STATUS["mode"]` 经全仓 grep 确认无
    生产消费者（`_stream_status_text` 仅被 `tests/tui/test_display.py` 引用）。
  - markdown 主题的实际输出经真实 `Console` 捕获 ANSI 验证：`*斜体*` 输出 `ESC[39m`
    与正文无差异，H1 与 H6 均为裸 bold，`~~删除线~~` 仍走 rich 默认 `ESC[9m`。
  - `Keys.Any` 与 `BracketedPaste` 的匹配关系经 prompt_toolkit 实测确认，含换行的粘贴
    在 wizard 中被 `isprintable()` 丢弃。
  - `_TASK_PANEL_GLYPHS` 的 ASCII-only 规则与同 region 其余五处非 ASCII 渲染经逐处
    定位确认。
  - 三套复数写法与时态词对表经全仓 grep 逐处定位；用户可见字面量数量为启发式统计，
    已在基线中标注其模式与误报风险。
- 偏差：
  - 最初打算把"死代码清理"与"token 层重建"合并为一个阶段，核对后放弃——前者外观零
    差异、后者需要先确定截断与时长的最终行为，合并会使快照验收失去判别力。因此拆为
    阶段 2、3、4 三步，并在总体阶段表中记录了 3 先于 4 的原因。
  - 初稿的目标结构以平铺文件描述分层，与本文档自己的 800 行阈值矛盾（三个现存文件超
    阈值）。改为以目录表达分层后，新增不变量 14、问题条目 S10、阶段 2B 与 9D，并补记了
    物理分解必须跨阶段 9 前后两段执行的原因。
  - 本阶段完成初稿后追加了 i18n 接口预留需求，计划相应修订：目标结构新增文案目录层，
    不变量由 10 条扩为 13 条（原第 10 条"文案统一"拆为外置、形态、拼接、提示一致四条），
    问题盘点新增 T10–T12，待裁决决策新增 D11–D14 且 D5 的问法从"wizard 用什么语言"改为
    "默认 locale 与现有中文文案的归属"，总体阶段新增 9B、9C 两行。修订原因随各处记录，
    原有条目的编号和描述未被覆盖。
- 遗留风险：
  - 阶段 1 的场景集覆盖度决定后续所有阶段的验收强度。审批面板、回放路径与 live region
    的多行增量渲染最难覆盖，若场景集遗漏，纯重构阶段的"零差异"会是假阳性。
  - 14 项待裁决决策中有 5 项（D2、D3、D7、D9、D14）改变的是长期取向，一旦落地再反悔的
    代价高于其余条目；D14 尤其如此，简化方案一旦选定，后续要支持多复数形式语言需要重做
    全部计数短语的调用点。
  - i18n 接口只在默认 locale 下被验证。目录形式、占位符约定与回退行为是否真的够用，要到
    第一次接入第二种语言时才会暴露；本次可以做的是在阶段 9C 用一份仅覆盖少量 key 的伪
    locale 跑通解析与回退路径，避免接口在"只有一份目录"的条件下被设计成事实上的常量表。
  - 目标结构把 15 个文件变成约 45 个，跨文件跳转次数上升。判据是"读一个关注点的成本"
    而非"文件总数"，但若某个包的 facade 变成必读的中转层（改任何一处都要先读
    `__init__.py` 才知道实现在哪），收益会被抵消。阶段 2B 完成后应实测一次：随机取三个
    典型修改点，统计需要读入的行数与改动前对比。
  - `tests/tui/` 当前 52 个文件平铺。源码包化后，测试是否跟随镜像目录由 AGENTS.md 的
    "按行为归属而非按目录镜像"规则裁量，本文档不预先规定；但阶段 2B、9D 若移动测试文件，
    必须按 `doc/test_suite_migration.md` 的等价性协议记录 node ID 守恒。
  - `austere/core/` 与 `austere/app/` 的用户可见字符串不在范围内，因此重构后 TUI 已外置、
    而经 core 冒泡到终端的错误消息仍是硬编码英文。这是有意的范围切分，但意味着"整个 CLI
    可翻译"这一目标本次不成立。
- 下一阶段：进入计划模式，制定阶段 1 的场景清单、快照存储形式（ANSI 原文还是归一化
  文本）、生成与比对方式，以及它与现有 `tests/tui/conftest.py` fixture 的关系。场景集
  需要额外覆盖计数短语的单数/复数分支与时态分支，否则阶段 9B 的差异无法逐条对应。

### 阶段 1：渲染快照基线设施

- 日期：2026-08-13。
- 状态：已完成。
- 类别：设施。
- 范围：新增 `tests/helpers/tui_snapshot/` 包（场景注册表、钉扎 harness、生成
  CLI、8 个场景族共 153 个场景）与 meta-test `tests/tui/test_snapshot_facility.py`。
  明确不做：不改 `austere/` 任何源码（包括「顺手」把 `_format_time` 改成可注入、
  把 `_last_done_word` 纳入 reset、修 `1 tools` 复数错——现状如实入快照）；不清
  死代码（阶段 2）；不动 `tests/tui/conftest.py` 现有 fixture；不引入第三方快照
  库（pytest 插件面保持 pytest + pytest-asyncio）；不提交任何快照产物。
- 执行基线：提交 `a924c3f8`，分支 `feat/sub_agent`，开始时工作区干净。产品源文件
  零修改（`austere/tui/` 仍为 15 文件 10790 行）。快照基线生成命令
  `uv run python -m tests.helpers.tui_snapshot --out DIR`，153 场景 303 产物 +
  manifest.json。pytest items：`tests/tui` 690 → 695，全仓 2562 → 2567（+5 条
  meta-test）。
- 依赖决策：不依赖 D1–D14 的任何待裁决条目。计划期裁决了四个设施内决策并已
  实施：① 存储形式——console 场景同一次渲染双导出（`.txt` 纯文本供定位、
  `.ansi` truecolor 保真，阶段 4–7 的颜色/字形回归靠后者），prompt_toolkit 面
  序列化为带样式的归一化 fragment 文本（`.fragments` + `.txt`），选择菜单/向导
  取写屏栅格；② 生成与比对——场景集是代码入库、快照是产物不入库，阶段工作流
  为基线 commit 生成 → 改动后生成 → `diff -r`；`diff -r` 是验收命令本身，所以
  manifest 只含与源码版本无关的运行数据（场景数、几何、库版本、平台），刻意
  不含时间戳、临时路径与 git 状态——commit/dirty 跨阶段必变，写进产物会让
  「快照零差异」永不成立，它们只随 CLI stdout 输出、由操作者记入台账；
  ③ 与 conftest 并行不改动，harness 自带 `pinned_tui_environment()`
  （unittest.mock，不依赖 pytest）；④ 8 项确定性钉扎清单（console 几何与
  truecolor、随机词桩、冻结时钟、TZ=UTC、临时 cwd/HOME、payload 时长纪律、
  InMemoryHistory、每场景全量 reset + 非 tty stdin 桩）。
- 修改文件：新增 `tests/helpers/tui_snapshot/`（`registry.py` 67、`harness.py`
  256、`__init__.py` 37、`__main__.py` 121；`scenarios/` 下 `transcript.py` 607、
  `tools.py` 390、`live.py` 251、`approval.py` 237、`screens.py` 219、
  `replay.py` 149、`sheets.py` 110、`markdown.py` 68、`_common.py` 29、
  `__init__.py` 18）；新增 `tests/tui/test_snapshot_facility.py` 82；修改本台账。
  无删除、无移动。行数为提交前评审修复（见「已处理问题」）之后的终值。
- 消除的问题条目：无（设施阶段不消除盘点条目）。相反，多个条目的现状被显式固化
  进基线以便后续阶段对照：T1 双省略号与 T2 截断差异（`sheets/ellipsis-and-clip`）、
  T3 四种时长格式（`sheets/duration-formats`）、T10/T11 计数与时态矩阵
  （`sheets/counting-tense-matrix` 等，含 `1 tools` 现状）、C11 markdown 压平现状
  （`markdown/headings-h1-h6`、`emphasis-and-links`）、I6 轮换词（钉扎为确定序列
  后仍可见轮换行为，`transcript/turn-marker-variants`）。
- 建立的不变量：无新增设计不变量；建立的是后续全部阶段的验收手段。设施自身由
  meta-test 守恒：场景 key 唯一；`events._HANDLERS` 的每个 EventKind 被覆盖
  （新增 handler 即红）；`tool_renderers._REGISTRY` 与 fixtures 表严格相等
  （新增 renderer 必须补 canonical fixture）；7 张原语对照表在位；同进程连跑
  两遍逐字节一致。
- 快照结果：设施类，基线自比对零差异——同一 commit 连续两次 CLI 生成（153 场景、
  303 产物 + manifest）`diff -r` 零差异；meta-test 进程内双跑逐字节一致。场景
  分布：tools 56（42 个注册表驱动 + 14 专项）、transcript 31、live 19、screens
  17、approval 11、sheets 8、markdown 6、replay 5。
- 文件规模：最大 `scenarios/transcript.py` 607 行；全部新文件低于 800 行阈值；
  无已拆分文件回长。
- 测试变更：新增 `tests/tui/test_snapshot_facility.py` 5 项（key 唯一、kind 覆盖、
  renderer fixtures 相等、原语表在位、双跑一致），POSIX-only（Windows skip，
  与基线的平台声明一致）。既有测试零修改。
- 验证：`uv run pytest tests/tui` → 692 passed, 3 skipped（3 条 skip 为既有
  Windows 剪贴板条目）；`uv run pytest` → 2564 passed, 3 skipped；
  `uv run ruff check .` → All checks passed；`uv run ruff format --check .` →
  554 files already formatted。CLI 双次生成 `diff -r` 零差异（见「快照结果」）。
- 边界检查：`git status` 仅两个新增测试路径，`austere/` 零改动；快照产物只写入
  `--out` 指定目录（验证用 /tmp，已删除），仓库内无产物、无临时脚本。
- 已处理问题：
  - `run_scenario` 收尾顺序缺陷：先还原 console 再重置流状态，会把 display 攥着
    的延迟 markdown 打到真实 stdout——改为先重置流状态（残余落进即将丢弃的快照
    console）。
  - rich 超链接 OSC-8 id 来自 `rich.style._id_generator`（导入期随机播种、进程内
    单调递增的计数器），跨进程随机、同进程两遍不等，两头都破坏逐字节比对——钉扎
    环境每次进入替换为全新 `count(1)`。
  - 阶段内评审（提交前）确认四项缺陷并已修复：① manifest 内嵌 git commit/dirty
    会让跨 commit 的 `diff -r` 永不为零、与验收协议直接冲突——git 状态移出
    manifest、只随 stdout 输出；② console 场景若把延迟流留过捕获点，内容会从
    快照静默消失（实测 153 场景仅一个 fragments 场景命中、无实际丢失）——harness
    在捕获后重放 reset，console 场景一旦有残余输出立即 AssertionError；③ CLI
    复用非空 `--out` 目录会残留已删除/改名场景的陈旧产物、让 `diff -r` 失真
    （已复现）——改为拒绝非空目录；④ 三组重复字面量（固定 ts、计划文档、
    sha256）收敛为单一来源（`scenarios/_common.py` 与 `harness.FIXED_TIME`）。
- 偏差：
  - 计划写「patch `adapter.time` / `display.time` 与两处 `random`」，实现为模块名
    绑定级替换（SimpleNamespace 桩），刻意不碰全局 `time`/`random` 模块：approval
    场景经 `asyncio.run` 驱动，冻结全局 `monotonic` 会挂起事件循环。
  - 计划估计 100–140 个场景，实际 153（tools 族由注册表驱动自动生成，比逐个手写
    覆盖更全）。
  - 计划的向导「fragments + 栅格双份」简化为仅栅格：向导的 `get_fragments` 经
    `get_app()` 取宽度，无 app 上下文时的回退宽度是又一个隐式变量；栅格化
    （SizedDummyOutput + 写屏）把宽度显式钉住，一份即够。
- 遗留风险：
  - 场景集的覆盖上限即后续阶段「零差异」的置信上限。已知未覆盖面：交互式
    prompt_toolkit 事件循环（键位驱动的向导中间态、菜单翻页后状态）、审批面板的
    tty 分支（panel-in-header 路径在非 tty 桩下不可达）、`bash_output` 的取消
    路径。这些面的回归仍由既有 `tests/tui` 行为测试守。
  - `.ansi` 快照对 rich/pygments 版本敏感（manifest 记录版本号）；升级依赖会产生
    大面积 ansi diff，必须作为独立变更处理并重建基线，不得混入重构阶段。
  - `rich.style._id_generator` 是对 rich 私有符号的补丁，rich 升级可能改动其实现
    ——meta-test 的双跑比对会立即暴露，届时调整钉扎方式。
  - 基线 POSIX-only（展示路径分隔符依赖 `os.sep`，`events._display_path_separators`）；
    meta-test 在 Windows skip。
  - 覆盖守恒的 `kind:*` 标签是场景自声明的：新增 handler 时理论上可以只补标签
    不补真场景，靠评审把关（renderer 一侧因 fixtures 表与注册表严格相等而是
    硬约束）。插桩分发计数的彻底修法成本高于当前收益，暂不做。
  - 跨进程确定性没有自动守门：meta-test 只做进程内双跑，`diff -r` 是手工步骤。
    本阶段实测 `PYTHONHASHSEED=0` 与 `424242` 两个独立进程全量生成零差异，但
    这是一次性事实——依赖升级或新增场景后应重跑双进程比对。
- 下一阶段：阶段 2（死代码与死样式清零）。开始前在其基线 commit 现场生成一份
  快照；C12/T9 清单内符号删除后要求快照零差异。注意 `_stream_status_text` 目前
  被 `sheets/duration-formats` 对照表引用——若阶段 2 按 T9 删除它，该对照表行
  属于「设施随删除同步调整」，须在阶段 2 记录中显式登记而不是留下失效引用。

### 阶段 2：死代码与死样式清零

- 日期：2026-08-13。
- 状态：已完成。
- 类别：纯重构。
- 范围：删除 C12/T9 清单中经复核确为生产零消费者的符号：4 个样式 key
  （`toolbar.tool.stderr`、`approval.hint`、`label.compact`、`code`，含级联孤儿
  `PALETTE["code_fg"]`）、`layout.microlabel()`、`display._stream_status_text()`、
  `_DEFAULT_STATUS["mode"]`（连同 `apply_status` 的写入行）。明确不做：不动
  `selected` 与 `markdown.item.number`（计划期核实为盘点误判，见「已处理问题」）；
  不改 `_tool_output_line_text` 的 `stream` 死形参签名（不在 C12/T9 清单）；不清
  T4 的 `label_sep` 字面量等其他盘点项；不动 `tests/tui/conftest.py`；不删 app 层
  `SessionStatus.mode` 协议字段（TUI 范围外）。
- 执行基线：提交 `96194816`，分支 `feat/sub_agent`，开始时工作区干净。涉及源文件
  （行）：`theme.py` 122、`prompt.py` 767、`layout.py` 360、`display.py` 579、
  `adapter.py` 2110。快照基线在同一 commit 现场生成
  （`uv run python -m tests.helpers.tui_snapshot --out DIR`，153 场景 303 产物）。
  pytest items：`tests/tui` 695，全仓 2567。
- 依赖决策：D1，2026-08-13 裁决为删除 `toolbar.tool.stderr`——认可渲染层现状
  （`events._tool_output_line_text` 的注释明确 stdout/stderr 统一渲染、不区分
  颜色），阶段 5 不再回访 stderr 着色。
- 修改文件：修改 5 个产品源文件（全部为删除）：`theme.py` 122→118（三个样式 key
  与 `code_fg`）、`prompt.py` 767→766（`toolbar.tool.stderr`）、`layout.py`
  360→343（`microlabel()`）、`display.py` 579→568（`_stream_status_text()` 及随之
  孤儿的 `rich.text.Text` import）、`adapter.py` 2110→2108（`"mode"` 默认条目与
  写入行）；修改 2 个测试/设施文件：`tests/tui/test_display.py`（摘死断言并改名，
  见「测试变更」）、`tests/helpers/tui_snapshot/scenarios/sheets.py`（duration 表
  摘行）；修改本台账（C12 更正注、D1 裁决、阶段表状态、本记录）。无新增、无删除
  文件、无移动。`austere/tui/` 10790→10755 行。
- 消除的问题条目：
  - C12 部分消除后关闭：清单 6 个 key 中 4 个确认零引用并删除；其余 2 个
    （`selected`、`markdown.item.number`）核实为误判、非死样式，不删除，已在盘点
    表 C12 行追加更正注。
  - T9 全部消除：`microlabel()`（全仓零调用，其 docstring 中「禁止 UPPERCASE」
    规则的唯一代码内表述随之消失，该规则由本台账 T5 行引述在案）；
    `_stream_status_text()`（被 `adapter._execution_row` 取代的 Rich 版旧实现）；
    `_DEFAULT_STATUS["mode"]`（全仓零读取点，`test_prompt_toolbar_styles.py` 反向
    断言其不渲染，删除后仍绿）。
- 建立的不变量：无新增设计不变量。删除符号的零引用由逐符号 `git grep` 复核与
  ruff F401 守住（一次性验证，非常驻检查）。
- 快照结果：纯重构，零差异。三点比对：基线 commit 生成快照 A → 仅设施同步
  （sheets.py 摘行）后生成 A' → 产品删除后生成 B（均 153 场景 303 产物）。
  `diff -r A' B` 严格零差异，是产品删除渲染中性的直接证明；`diff -r A B` 仅
  `sheets/duration-formats.{txt,ansi}` 各少一行 `stream text`，即阶段 1 记录预告、
  本阶段显式登记的「设施随删除同步调整」，非验收违例。
- 文件规模：本阶段只删不增；最大涉及文件 `adapter.py` 2108 行为既有超阈值文件
  （本阶段 −2 行，其分解属阶段 9D 既定范围）；无已拆分文件回长。
- 测试变更：`tests/tui/test_display.py` 的
  `test_stream_status_does_not_include_raw_markdown_body` 摘除对已删
  `_stream_status_text` 的 4 行断言，保留 feed_markdown 缓冲与 hide 冲刷的活断言，
  改名 `test_feed_markdown_holds_incomplete_block_until_hide` 以反映剩余行为；
  import 块同步删除该符号。无测试删除，收集数不变。设施同步：sheets.py
  `duration-formats` 表摘除 `_stream_status_text` 两行与孤儿 import
  `tui_display`，「四种时长格式」注释改为三种并注明第四种随本阶段消失；
  `sheet:duration` 覆盖守恒场景保留在位。
- 验证：`uv run pytest tests/tui` → 692 passed, 3 skipped；`uv run pytest` →
  2564 passed, 3 skipped；`uv run ruff check .` → All checks passed；
  `uv run ruff format --check .` → 554 files already formatted。收集数不变
  （`tests/tui` 695、全仓 2567）。逐符号 `git grep` 复核：全部删除符号在
  `austere/` 与 `tests/` 零代码引用（`_stream_status_text` 仅剩 sheets.py 注释里
  的删除缘由说明文字）。
- 边界检查：`git diff` 仅 5 个 `austere/tui/` 源文件（纯删除）、2 个测试/设施
  文件与本台账；core/app 零改动。/tmp 快照产物已删除，无临时脚本。
- 已处理问题：
  - 盘点 C12 两项在计划期核实中被推翻：`selected` 是 prompt_toolkit 内建样式
    class（`styles/defaults.py` 定义默认 `reverse`；`HighlightSelectionProcessor`
    由 `BufferControl` 默认注入并发出 `class:selected`，本仓 `input_app.py` 的裸
    `BufferControl` 正在消费），删除会让输入框选区从 accent 橙退成终端反色并使
    `test_prompt_toolbar_styles.py` KeyError；`markdown.item.number` 被 rich 有序
    列表编号消费（本仓 `CompactListItem` 只覆写 `render_bullet`，`render_number`
    继承 rich 并 `get_style("markdown.item.number")`），删除会使编号回落 rich 默认
    cyan 并产生快照 diff。两者根因相同：阶段 0 的死样式判定脚本只扫了本仓，未覆盖
    库侧消费。
  - 删 `_stream_status_text` 后 `display.py` 顶部 `rich.text.Text` import 孤儿化，
    ruff F401 抓出，一并删除并复跑快照比对（仍零差异）。
  - C12 行号笔误（`label.compact` 实为 theme.py:50、`code` 实为 :56，盘点写 78）
    不影响符号定位，未改盘点原文。
- 偏差：无——按批准计划执行，含计划中预告的级联删除（`code_fg`）与设施同步。
- 遗留风险：
  - 死样式判定必须同时扫库侧消费：prompt_toolkit 内建 class 名单
    （`styles/defaults.py`）与 rich 包内 `get_style("...")` 调用点。阶段 4（token
    重建）与阶段 5（色板归一）处理样式 key 时必须复用这条判据，否则会重蹈
    `selected` / `markdown.item.number` 的误判。
  - `events._tool_output_line_text` 仍接收 `stream` 死形参（调用点传入后即被
    丢弃）；D1 裁决后它彻底失义，但签名清理不在 C12/T9 清单内，留给阶段 9
    （事件流收敛）顺路处理。
  - 「禁止 UPPERCASE」设计规则的代码内表述已随 `microlabel` 消失，现仅存于本台账
    T5 行；阶段 3 裁决大小写约定时以台账为准。
- 下一阶段：阶段 2B（无状态层物理分解）。开始前在其基线 commit 现场生成快照；
  按「移动类阶段」附加要求准备 facade 再导出的可用性验证，若移动测试文件则按
  `doc/test_suite_migration.md` 记录 node ID 守恒。

### 阶段 2B：无状态层物理分解

- 日期：2026-08-13。
- 状态：已完成。
- 类别：纯重构（移动类）。
- 范围：四组无状态模块按目标结构拆包——`tool_renderers.py`(2315) → `tools/` +
  `blocks/`、`renderer.py`(584) → `screens/`、`layout.py`(343) → `layout/`、
  `markdown.py`(203)+`markdown_wrap.py`(291)+`markdown_stream.py`(299) →
  `markdown/`；注册机制去中心化（`_register_builtins()` 解散为各 renderer 模块
  尾部的 `register(...)`，值与注册名不变）；随迁清除两个零消费者死符号
  `renderer.print_group`、`tool_renderers._markdown_body`（计划期用户裁决，
  T9 同类补充）。明确不做：不动 `events.py`/`adapter.py`/`prompt.py`/
  `input_app.py`（有状态部分属阶段 9/9D）；不建 `layout/text.py`（当前无截断/
  大小写内容，阶段 3 创建）；不移动任何测试文件；不改历史台账类文档
  （`test_suite_migration.md`、`reduce_approval/` 的旧路径引用保持原文）；
  不顺手清 T4 等其他盘点项；不改 `_tool_output_line_text` 死形参。
- 执行基线：提交 `0110e0c5`，分支 `feat/sub_agent`，开始时工作区干净。涉及源
  文件（行）：`tool_renderers.py` 2315、`renderer.py` 584、`layout.py` 343、
  `markdown.py` 203、`markdown_wrap.py` 291、`markdown_stream.py` 299（合计
  4035）。快照基线在同一 commit 现场生成（153 场景 303 产物）。pytest items：
  `tests/tui` 695，全仓 2567。
- 依赖决策：不依赖 D1–D14 待裁决条目。计划期裁决并已实施：①「facade 保持既有
  import 路径」解释为**包根门面**而非旧模块名 shim——目标结构本身已无
  `renderer.py`/`tool_renderers.py`，空壳 shim 与不变量 14 冲突且会让
  layer-boundary 路径守卫静默扫空文件；`layout`、`markdown` 包化后路径逐字
  不变，`renderer→screens`、`tool_renderers→tools/blocks`、
  `markdown_wrap/_stream→markdown.{wrap,stream}` 更新全部调用方（全仓无
  monkeypatch 依赖旧模块路径）。② 目标树之外新增 `tools/registry.py`：
  `renderers/subagent.py` 需要 `get_renderer` 而 `tools/__init__.py` 需要
  import 全部 renderer 模块触发注册，注册表不独立成文件即成环。③ 死符号
  处置与 ④ 提交标记 `[stg2B]` 为用户裁决。
- 修改文件：新增 5 个包共 30 个文件（`layout/` 4：`__init__` 49、`rules` 150、
  `naming` 124、`counting` 75；`markdown/` 4：`__init__` 20、`document` 203、
  `wrap` 291、`stream` 299；`blocks/` 5：`__init__` 23、`clamp` 161、`diff`
  221、`lang` 89、`result` 90；`tools/` 12：`__init__` 59、`base` 272、
  `registry` 21、`renderers/` 下 8 个域文件 77–352；`screens/` 5：`__init__`
  52、`banner` 74、`listings` 178、`replay` 222、`notices` 136）。删除 6 个旧
  模块（上列基线文件）。移动关系：`layout.py`→`layout/rules.py`（修剪）、
  `markdown.py`→`markdown/document.py`、`markdown_wrap.py`→`markdown/wrap.py`、
  `markdown_stream.py`→`markdown/stream.py` 经 git 重命名保留；
  `tool_renderers.py`/`renderer.py` 为一对多拆分，git 记为删除+新增。修改调用
  方与契约：产品 3 文件（`adapter.py`、`events.py`、`display.py` 仅 import
  行）、测试/设施 26 文件（import 机械替换 + 2 处契约同步）、现状文档 4 处
  （`v2_architecture.md`、`frontend_integration.md`、`agent_reference.md`、
  `v2_current_structure.md`）。`austere/tui/` 10755 → 11137 行（+382，为 24 个
  实现文件重复的 import 头/docstring 固定开销）。
- 消除的问题条目：S10 部分消除——无状态四组全部拆至阈值下（拆前超阈值 3 个
  文件中 `tool_renderers.py` 2315 已消除）；`events.py` 1703、`adapter.py`
  2108、`input_app.py` 903 仍待阶段 9D（有状态部分，属该行既定范围）。
- 建立的不变量：不变量 14（一个文件一个被读取的理由）在无状态层成立，由包
  结构本身与 800 行阈值守；facade 只做再导出由人工评审守（登记遗留）。
- 快照结果：纯重构，**严格零差异**——基线 commit 快照 A vs 拆包后快照 B，
  153 场景 303 产物 `diff -r` 逐字节一致（本阶段设施只改 import 路径不动场景
  语义，无需中间基线）。
- 文件规模：最大新文件 `tools/renderers/subagent.py` 352 行，全部低于阈值；
  无已拆分文件回长。读取成本实测（阶段 0 遗留要求）：三个典型修改点的需读入
  行数——bash 审批面板 2315→237（`renderers/execution.py`；连基类 `base.py`
  272 也仅 509）、/stats 屏 584→178（`screens/listings.py`）、review diff
  渲染 2315→221（`blocks/diff.py`）。
- 测试变更：无测试增删，全部为 import 路径机械替换（20+ 文件）加两处契约
  同步：① `test_tool_renderers_registry.py` 的 `__module__` 相等判断改为
  `.startswith("austere.tui.tools.")`——原判断在拆包后会静默跳过全部内建
  renderer，测试绿着变哑；② `test_layer_boundaries.py` 的
  `_TUI_CONSUMER_MODULES` 从 4 条手写路径改为**按包收集**：adapter/events 两个
  固定条目 + `screens/`、`blocks/`、`tools/` 三个包 rglob 实现文件（排除只做
  再导出的 `__init__.py`），今日展开仍为 20 个；空包守卫让包改名/删除时立即
  AssertionError，而不是静默掉出扫描。三个私有名的导入改从 owning 包取：
  `_ClampedOutput`/`_render_review_diff`/`_guess_lang` ←
  `austere.tui.blocks`。设施同步：4 个场景文件与 meta-test 仅 import/别名/
  docstring 更新，场景语义零改动。
- 验证：`uv run pytest tests/tui` → 692 passed, 3 skipped（collected 695 不
  变）；`uv run pytest` → 2580 passed, 3 skipped；`uv run ruff check .` → All
  checks passed；`uv run ruff format --check .` → 578 files already formatted。
  passed/skipped 的划分随环境变化（integration 条目按 API key 等条件 skip）；
  collected 总数是守恒量：全仓 2567→2583，+16 全部来自 layer-boundary 参数化
  名单 4→20，逐项对账成立。facade 可用性验证（移动类附加要求）：脚本逐包 import 五个包根
  的全部再导出符号（含 11 个下划线名）、断言 `len(_REGISTRY) == 42` 且全部
  renderer 的 `__module__` 落在 `austere.tui.tools.renderers.*` 8 个模块；
  grep 确认全仓（历史台账除外）无 `austere.tui.tool_renderers` /
  `austere.tui.renderer` / `markdown_wrap` / `markdown_stream` 残留引用。打包
  验证：`uv run python scripts/build_wheel.py` 通过——24 个新子模块全部编译为
  平台 `.so`，6 个 facade `__init__.py` 保持明文，wheel 校验器通过（产物已
  清理）。
- node ID 守恒（移动类附加要求）：未移动任何测试文件，node ID 守恒项不适用
  ——依据 AGENTS.md「mirror per behavior, not per directory」与
  `doc/test_suite_migration.md` 先例（`tests/core/runtime/` 未建立），源码
  内部拆包不构成建测试子目录的理由。唯一 node ID 变化单列：
  `test_tui_does_not_reach_into_runtime_or_history_objects` 的参数化 ID 即
  文件路径，随扫描名单更新由 4 个变为 20 个（含 +16 收集数）。
- 边界检查：`git diff` 中 `austere/` 改动全部在 `austere/tui/`（core/app 零
  改动，`app/views` 未触碰）；/tmp 快照与 dist 产物已清理，无临时脚本。
- 已处理问题：
  - `renderers/utility.py` 拆出后缺 `typing.Any` import（`_parse_json_object`
    的注解），ruff F821 抓出补齐。
  - `display.py` 的 `markdown_stream` 替换后与既有 `markdown` import 成两个
    相邻块，ruff isort 合并。
  - `tool_renderers.py:1242` 的 `# ── registry ──` 分节横幅位置与内容不符
    （其后是 Skill/Plan/Interaction），随拆包丢弃。
  - 阶段内评审（提交前）确认四项问题并已修复：① layer-boundary 扫描名单为
    20 条手写路径、无完整性断言——`renderers/` 是按域持续新增文件的目录，
    新文件会被静默漏扫（改前 4 条名单同样靠人工维护，但新增 TUI 顶层模块是
    罕见事件，2B 把暴露面放大了数量级）——改为按包 rglob 收集 + 空包守卫
    （见「测试变更」②）；② `tools/__init__.py` 的「导入即注册」块只列 7 个
    模块，subagent 靠符号再导出语句顺带导入、依赖隐蔽一层——补进显式块对齐；
    ③ `events.py:690-691`/`:1222` 两条解释「为什么必须函数级导入」的注释仍指
    已删除的 `renderer`/`tool_renderers` 模块名——更新为 `screens.replay`/
    tools 包；④ 本记录曾记 `blocks/__init__` 17 行，实为 23（17 是 ruff
    整理 import 前的行数）——已更正，其余 29 个新文件行数复核一致。
- 偏差：计划估 24 个新文件，实际 30（计划少数了各包 `__init__.py` 与
  `renderers/__init__.py`）；其余按批准计划执行。
- 遗留风险：
  - 跨模块私有名依赖原样保留：五个包门面再导出 11 个下划线名（测试/快照/
    adapter 的既有契约），`renderers/subagent.py` 跨模块继承 execution 的
    私有基类 `_BackgroundTaskCompanionRenderer`——均登记待阶段 9「私有名提升
    公开 API」收敛，在此之前 facade 私有段属人工评审守。
  - merged-execution 鸭子类型契约（`render_merged_result`/`execution_ok`）
    现横跨 `renderers/execution.py` 与 `renderers/subagent.py` 两个文件，仅
    `tools/base.py` 的类注释描述它。
  - `_REGISTRY` 完整性依赖 `tools/__init__.py` import 全部 8 个 renderer
    模块；漏 import 由 `test_snapshot_facility.py` 的 fixtures/_REGISTRY 严格
    相等断言守住（报错形态是「orphan fixtures」）。
  - T10 九处复数文案随拆包散至五个文件，阶段 8/9B 的找齐清单：
    `blocks/clamp.py` 2 处、`blocks/result.py` 2 处（`_result_block` 与
    `_capped_code` 各一）、`blocks/diff.py` 1 处、`renderers/utility.py`
    2 处、`renderers/web.py` 2 处。
  - S4 的「头行+截断正文+省略脚注」在拆包后的落点：`blocks/result.py` 持有
    两份（`_result_block` 与第四份 `_capped_code`，后者为本阶段核实补记），
    另两份在 execution/subagent 的 `render_merged_result` 与 events.py 流式
    窗口；阶段 8 在 `blocks/result.py` 合一。
  - 拆包固定开销 +382 行（import 头与 docstring 重复），后续阶段行数对比以
    11137 为新基准。
- 下一阶段：阶段 3（文本原语收敛）。开始前裁决其外观差异对应的决策项；
  `layout/text.py` 由该阶段创建；5 份截断实现的收敛将改变输出宽度，须在其
  基线 commit 现场重新生成快照并逐条对应差异。

### 阶段 3A：文本原语收敛（纯重构段）

- 日期：2026-08-13。
- 状态：已完成。
- 类别：纯重构。
- 范围：建 `layout/text.py`（`truncate` 单一 cell 截断、`ELLIPSIS`/`LABEL_SEP`
  唯一派生点，`truncate` 签名预留 locale 形参）；`theme.py` GLYPHS 新增
  `ellipsis` token；同值折并——`adapter._clip_to_width`（6 调用点）与
  `notices._fit_command` 核心循环折入 `truncate`；全部代码路径 `…` 字面量改引
  `ELLIPSIS`（值同）；T4 分隔符路由——约 42 处字面量 `" · "` 渲染点与约 60 处
  `f" {GLYPHS['label_sep']} "` 惯用式全部改走 `LABEL_SEP`。明确不做：不翻转
  4 份字符计数截断（`_compact_text`/`_clip`/events `clip`/subagent 标签，3B）；
  不改 `...` 三处省略号字符（3B/D15）；不动时长（3B/D16）；不动
  `blocks/clamp.py` Segment 级钳制（S4/阶段 8）；不动 3 处无标记硬切；不做
  T5 大小写（用户裁决，去向注见 T5 行）；不动 core 侧（subagent brief 的
  core 侧同逻辑截断在 `core/tools/implementations/subagent/tool.py`，非 TUI
  范围）。
- 执行基线：提交 `59de2833`，分支 `feat/sub_agent`，开始时工作区干净。
  `austere/tui/` 11138 行；主要涉及文件（改前行数）：`theme.py` 118、
  `layout/__init__.py` 49、`adapter.py` 2109、`prompt.py` 766、`events.py`
  1703、`screens/notices.py` 136。快照基线在同一 commit 现场生成
  （`uv run python -m tests.helpers.tui_snapshot --out DIR`，153 场景 303
  产物）。pytest items：`tests/tui` 695，全仓 2583。
- 依赖决策：阶段拆分裁决（见阶段表下方拆分原因段）与 T5 不纳入裁决（均
  2026-08-13 用户裁决）；D15 的 token 承载部分（`GLYPHS["ellipsis"]` 键由本
  阶段建立，取值 `…` 与现状多数派一致，字符归一属 3B）。D16 不依赖。
- 修改文件：新增 `layout/text.py`（45 行）与 `tests/tui/test_layout_text.py`
  （48 行，评审补充，见「测试变更」）；修改 19 个 `austere/tui/` 源文件
  （theme、layout/`__init__`、layout/naming、adapter、prompt、events、display、
  blocks/{clamp,diff,result}、screens/{banner,listings,notices,replay}、
  tools/base、tools/renderers/{execution,plan,subagent,utility,web}）与 1 个
  设施文件（`tests/helpers/tui_snapshot/scenarios/sheets.py`，import 与两行
  标签）；修改本台账。无删除、无移动文件。`austere/tui/` 11138 → 11176
  （+38：text.py 45 − 折并净删除 + 评审补注释与 import）。
- 消除的问题条目：
  - T4 全部消除：`label_sep` 绕过清零——字面量渲染点与惯用式全部经
    `LABEL_SEP` 单点派生（`grep` 复核：`austere/tui/` 渲染路径无 `" · "`
    字面量残留，`label_sep` 组合仅剩 theme 定义与 text.py 派生行）；
    `prompt.py` 首次消费 token，`input_app.py` 经核实本就无渲染字面量。
  - T1/T2 部分消除（值不变部分）：ellipsis token 建立；6 份单行截断中
    2 份 cell 版（`_clip_to_width`、`_fit_command` 核心）折入 `truncate`。
    其余 4 份字符版与 `...` 字符归一由 3B 消除。
- 建立的不变量：不变量 1 的省略号/分隔符部分（token 唯一定义、`LABEL_SEP`
  唯一派生）——grep 一次性验证 + 快照守；不变量 3 的单行截断部分在 cell 版
  内成立（`truncate` 唯一实现），字符版待 3B。
- 快照结果：纯重构，三点比对：基线 A → A'（设施同步 + 零消费者 text.py）
  差异仅 `sheets/ellipsis-and-clip.{txt,ansi}` 各 2 行标签文本
  （`_clip_to_width(...)` → `truncate(...)`，截断输出值逐字节一致）；
  A' → B（全部产品折并与路由）**严格零差异**（153 场景 303 产物 `diff -r`）。
- 文件规模：最大新文件 `text.py` 45 行；无新增超阈值文件；`adapter.py`
  2109→2088（既有超阈值文件，−21，其分解属阶段 9D）；无已拆分文件回长。
- 测试变更：既有测试零增删改——wizard/task-panel/wake-notice/bash-result 的
  `…` 行为断言不改而绿，作为折并等价性的行为证据。新增
  `tests/tui/test_layout_text.py` 6 项（width≤0、恰合宽不动、预算恰含、CJK
  不劈半字、放不下时退化为单个 `…`、ELLIPSIS/LABEL_SEP 的 token 背书），
  覆盖不变量 1/3 的文本部分；为评审发现「truncate 作为唯一实现无直接单测」
  的修复，是 3B 翻转字符版前的边界守卫。设施同步：sheets.py 仅 import 与
  两行标签（上文快照结果已登记）。
- 验证：`uv run pytest` → 2586 passed, 3 skipped（collected 2583 → 2589，
  +6 全部来自新增单测文件，逐项对账成立）；`uv run ruff check .` → All
  checks passed；`uv run ruff format --check .` → 580 files already
  formatted。grep 复核：`_clip_to_width`/`_clip_cells` 全仓零引用；分隔符
  残留复核见「消除的问题条目」。
- 边界检查：`git diff` 全部在 `austere/tui/` 与 sheets.py 及本台账；core/app
  零改动。/tmp 快照产物已删除，无临时脚本。
- 已处理问题：
  - 等价性误判被行为测试抓住：计划把 `_clamp_visual_lines` 尾行的
    `_clip_cells(x, width-1) + "…"` 折为 `truncate(x, width)`，但该 `…` 是
    **纵向省略标记**（末行无论长短都追加，标记「下面还有行」），而
    `truncate` 只在超宽时标记——2 个 wizard 钳制测试红。改为族内保留
    两行修剪 + 无条件缀 `ELLIPSIS` 并注明与 `_ClampedCommand` 同族，测试
    复绿。快照未抓到该差异（wizard 钳制路径无快照覆盖，阶段 1 已知缺口），
    行为测试是唯一守卫——这正是「wizard 测试必须不改而绿」被列为验收项的
    原因。
  - 摸底清单外实施中续发现 4 处分隔符字面量（events 的 policy 回退与
    compact 分节线两处、plan 的 exit_plan_mode 头），一并路由并回写 T4
    更正注。
  - `blocks/clamp.py` 改 ELLIPSIS 后一行超 120 列（E501），拆为 if/else。
  - 阶段内评审（提交前）五项发现的处置：① minor「truncate 无直接单测」
    成立——补 `tests/tui/test_layout_text.py` 6 项边界守卫；② nit「ELLIPSIS
    双语义」确认为本次引入的耦合（遗留风险已登记），调用点补语义注释；
    ③ nit「`_live_head` 预算用 get_cwidth、裁剪用 cell_len 混尺」成立——
    room 计算改按 `cell_len` 与 `truncate` 同尺（adapter 1485/1497 的
    toolbar 度量与 truncate 无交互，保持 get_cwidth）；④ nit
    「`_clamp_visual_lines` 回退循环 O(n²)」经复核不成立——wrap 已保证行宽
    ≤ width，循环至多执行一次（去掉一个 1–2 cell 字符即达标），实为 O(n)，
    不改实现、注释补上界说明；⑤ nit「locale 形参无消费者」属计划内预留
    （验收条目「格式化器签名可接 locale」明文要求），仅记录。
- 偏差：① `_clip_cells` 未按计划折入 `truncate`——属盘点归类修正（见
  「已处理问题」与 T2 更正注），其功能以纵向钳制惯用式的形态留在
  `_clamp_visual_lines` 内，归 S4 族由阶段 8 合一；② banner.py 漏出机械
  替换名单后手工处理（跨行拼接形态本就需手改）。其余按批准计划执行。
- 遗留风险：
  - `ELLIPSIS` token 同时承担「截断标记」与「前缀通配示意」（adapter 的
    bash remember 选项 `allow \`cmd …\``）两个语义；一符一义（不变量 8）
    由阶段 7 复核。
  - 纵向省略标记（wrap 后钳制 + 无条件尾缀 `…`）实为三份：
    `prompt._clamp_visual_lines`、`_ClampedCommand`、`_ClampedOutput`——
    S4 族清单由两份修正为三份，阶段 8 合一时不得漏掉 wizard 侧。
  - `truncate` 宽度函数取 rich `cell_len`，wizard 的软换行仍用
    prompt_toolkit `get_cwidth`；两库经逐字符实测（ASCII/CJK/全角/组合符/
    歧义宽度/本仓字形）完全一致，但依赖升级可能分化——快照与 wizard 行为
    测试守。
  - 4 份字符计数单行截断与 3 处 ASCII `...` 保持原状至 3B；3B 前它们与
    `truncate` 并存，不变量 3 在字符版上尚不成立。
- 下一阶段：3B（外观段）。在 3A 提交后的 HEAD 现场重新生成快照基线；全部
  差异逐条对应 D15/D16；`_compact_text`/`_format_duration_ms` 两个私有再
  导出契约随其唯一设施消费者同步移除。

### 阶段 3B：文本原语收敛（外观段）

- 日期：2026-08-13。
- 状态：已完成。
- 类别：外观变更。
- 范围：D15 翻转——`layout/text.py` 增 `compact`（折叠空白 + cell 截断）；
  删除 4 份字符计数单行截断（`tools/base._compact_text` 及其 20+ 调用点改
  `compact`、`prompt._clip` 改 `truncate`、events `clip` 闭包改 `compact`、
  subagent `_label` 内联截断改 `compact`）；3 处 ASCII `...` 归一 `…`
  （`_compact_text` 截断尾随删除消失、流式「earlier output omitted」注记、
  `regex_match` 脚注）。D16——`layout/counting.py` 增 `format_duration`
  （整秒制，locale 形参预留），删除 `format_elapsed` 与
  `listings._format_duration_ms`，3 种时长实现全部并入：turn 级 6 个调用点
  （spinner/面板/tool tail/turn 标记/subagent 成本）经 `format_turn_duration`
  整秒喂入口（评审后收敛，见「已处理问题」），工具脚注 2 处与 /stats 按
  原始毫秒喂入。两个私有再导出契约随唯一设施消费者移除
  （`tools._compact_text`、`screens._format_duration_ms`）。明确不做：不动
  纵向省略标记三份（S4/阶段 8）；不动无标记硬切 3 处；不动 Rich
  `overflow="ellipsis"` 4 处（Rich 内建，非实现重复）；不动 core 侧
  subagent brief 的字符截断（非 TUI 范围）；不做 T5。
- 执行基线：提交 `a9ae26f2`（3A HEAD），分支 `feat/sub_agent`，开始时工作区
  干净。`austere/tui/` 11176 行。快照基线在同一 commit 现场生成（153 场景
  303 产物）。pytest items：`tests/tui` 701，全仓 2589。
- 依赖决策：D15、D16（均 2026-08-13 已裁决，见决策表）。
- 修改文件：修改 16 个 `austere/tui/` 源文件（layout/{text,counting,
  `__init__`}、tools/{base,`__init__`}、tools/renderers/{execution,
  interaction,plan,subagent,utility,web}、events、adapter、prompt、
  screens/{listings,`__init__`}）、3 个测试文件（`test_events_tool_stream`
  两处注记断言、`test_input_app_turn_markers` 移除旧单测、
  `test_layout_text` 扩展）、1 个设施文件（sheets.py 两张表重写）；修改本
  台账。无新增/删除/移动文件。`austere/tui/` 11176 → 11184（+8，含评审轮
  的喂入口与 docstring 修正）。
- 消除的问题条目：
  - T1 全部消除：ASCII `...` 省略号清零，`…` 只在 `GLYPHS["ellipsis"]`
    定义一次。
  - T2 全部消除（更正注口径）：6 份单行截断 → `truncate`/`compact` 一对
    原语（compact = 折叠 + truncate，同一实现）；纵向标记三份属 S4 归
    阶段 8，无标记硬切 3 处经登记排除。
  - T3 全部消除：3 种时长实现 → `format_duration` 单一策略；粒度差异
    （turn 级整秒、工具级毫秒）由调用方喂入粒度表达，格式策略只有一份。
- 建立的不变量：不变量 3 在单行截断与时长上成立（各一份实现），由
  `tests/tui/test_layout_text.py` 单元守卫 + 全仓 grep（`format_elapsed`/
  `_format_duration_ms`/`_compact_text` 零残留）一次性验证；不变量 1 的
  省略号部分完全成立（`...` 清零）。
- 快照结果：外观变更。10 个场景（各 .txt/.ansi 成对，20 产物）差异，逐条
  对应 2 项决策（多对一，显式）：
  - D16（7 场景）：`approval/bash-approve-merged`、
    `approval/bash-safety-unavailable-approve`、
    `replay/event-backed-full-turn`、
    `transcript/safety-reviewed-safe-merged-bash`（均 `3210ms → 3s`）；
    `tools/special-bash-narrow-40`（`1100ms → 1s`）；`screens/stats`
    （`42.0s/7000ms/12.3s → 42s/7s/12s`、`9999ms/1666ms/3210ms →
    9s/1s/3s`）；`sheets/duration-formats`（表按单一曲线重写，设施同步）。
  - D15（3 场景）：`tools/special-web-search-overflow`（CJK query 由
    字符计 80 未截变为 cell 计 80 截断 + `…`；answer 尾 `...` → `…` 且改
    cell 计数）；`transcript/streamed-window-generic`（`... earlier output
    omitted` → `… earlier output omitted`）；`sheets/ellipsis-and-clip`
    （表按单一实现重写，设施同步）。
  - 其余 143 场景零差异；无无法对应决策的差异。
- 文件规模：最大改动文件 `events.py` 1703 行（既有超阈值，属 9D 范围）；
  新增代码集中在 `text.py` 54、`counting.py` 86，均远低于阈值；无已拆分
  文件回长。
- 测试变更：① `test_events_tool_stream.py` 两处流式注记断言 `...` → `…`
  （D15 有意变更）；② `test_input_app_turn_markers.py` 移除
  `test_format_elapsed_uses_minutes_over_60s`（其覆盖迁至
  `test_layout_text.py` 的 `test_format_duration_whole_second_strategy`，
  含原全部断言值的整秒等价形式）；③ `test_layout_text.py` 新增 3 项
  （compact 折叠+截断、format_duration 全曲线、format_turn_duration 整秒
  喂入口），守不变量 3 与 D16 的喂入约定。其余全部时长断言（`41s`、
  `1m 27s`、`1m 30s`、`12ms`、`5ms`、`0s`、`5s` 等）不改而绿——整秒制在
  turn 级与亚秒工具脚注上与现状逐字节一致，是 D16 裁决预期的直接验证。
- 验证：`uv run pytest` → 2588 passed, 3 skipped（collected 2589 → 2591：
  −1 移除 +3 新增，逐项对账成立）；`uv run ruff check .` → All checks
  passed；`uv run ruff format --check .` → 580 files already formatted。
  grep：`format_elapsed` 与 `_format_duration_ms` 全仓零残留；
  `_compact_text` 在 `austere/tui/` 与测试引用面零残留——
  `austere/core/persistence/store.py:191` 另有一个同名的持久化预览截断
  函数（sqlite_store 引用），与 TUI 无关、先于本阶段存在，不属收敛范围。
- 边界检查：`git status` 全部改动在 `austere/tui/`、`tests/tui/`、
  `tests/helpers/` 与本台账；core/app 零改动。/tmp 快照产物已删除，无临时
  脚本。
- 已处理问题：
  - sheets 重写脚本首跑因断言逻辑写反中止（未产生半改动，重跑成功）；
    `adapter._tool_tail_rows` 换名后一行超 120 列（E501），拆为续行表达式。
  - 阶段内评审（提交前）五项发现的处置：① minor「`_label` docstring 仍
    宣称与后台面板同界」成立——docstring 改为如实描述口径分歧（值同、
    度量不同，登记残差）；② minor「/stats 整秒精度回退是否接受」经用户
    复核裁决：维持 D16 整秒制，不为 /stats 增设例外；③ nit「grep 结论
    『全仓零残留』对 `_compact_text` 不准确」成立——core/persistence 存在
    先在的同名函数，验证结论改为限定范围（见「验证」）；④ nit
    「counting.py 模块 docstring 窄于职责」成立——扩写；⑤ nit「整秒喂入
    在 6 个调用点手写两种形式且无守卫」成立——收敛为
    `format_turn_duration` 喂入口（值恒等，快照差异集复验不变）加单测
    守卫。
- 偏差：无——按批准计划执行（含计划中预告的两个私有再导出契约移除）。
- 遗留风险：
  - wizard 自定义答案回显（`truncate(x, 40)`，字符→cell 的可见变化面）
    快照与行为测试双无覆盖，仅 `test_layout_text.py` 单元兜底——阶段 1
    登记的 wizard 覆盖缺口再次生效，若后续阶段补 wizard 交互场景应补此
    分支。
  - core 侧 subagent brief 先按 120 字符预截（`core/.../subagent/tool.py`），
    TUI 侧 `compact(…, 120)` 再按 cell 截——CJK brief 在 TUI 显示约 60 字
    （较 3B 前变短，属 D15 预期但无快照覆盖），后台面板行与 transcript 头
    对同一 summary 的显示长度可不同；`_label` docstring 已如实声明该分歧
    （评审修复）；core 侧那份字符截断不属 TUI 范围，未收敛。
  - `blocks/` 省略脚注文案（`… N more line(s)` 等 `(s)` 复数族）未动，
    属 T10/阶段 9B；S4 纵向标记三份属阶段 8。
  - 2B 登记的 11 个私有名再导出减为 9（`_compact_text`、
    `_format_duration_ms` 随消费者移除），其余仍待阶段 9。
- 下一阶段：阶段 4（design token 层重建，纯重构）。开始前按其范围核对
  PALETTE 全覆盖清单与样式表派生方案；死样式判定须复用阶段 2 的「库侧
  消费」判据。

### 阶段 4：design token 层重建

- 日期：2026-08-14。
- 状态：已完成。
- 类别：纯重构（含符号迁移）。
- 范围：PALETTE 收口全部本仓颜色定义（新增 11 个 token，值全部沿用现值）：
  `highlight_bg`、diff 四底色、`diff_hunk`（C4 的 yellow，仅收口不换色）、
  shimmer 两端点、`control_*` 三个 prompt_toolkit 具名 ANSI 色；ATELIER_THEME
  覆盖表提为具名常量 `THEME_STYLES` 并全量改为 token 派生；rich 侧 `prompt`
  key 改名 `user_message.prompt`（C1，唯一消费点 `screens/replay.py` 同步）；
  新建 `austere/tui/controls/` 包（本阶段只落 `style.py` + 包门面，9D 补控件
  文件），PROMPT_STYLE 全量迁入并由 PALETTE 派生，menu.\*/wizard.\* 四对同值
  key 由共享常量单一派生（S8，类名保留）；adapter shimmer 端点改从 PALETTE
  派生（C5）。明确不做：任何颜色值的改变（具名 ANSI 色转 truecolor 归
  D17/阶段 5；`diff_hunk` 换色归 C4/阶段 5）；adapter 面板行借用
  `class:menu.marker` 的错位（C8 族，阶段 5/10）；markdown 主题（阶段 6）；
  控件文件迁入 controls/（9D）；wizard/menu 类名合并（9D/10）；`selected` 与
  completion-menu 覆盖项的值（不动）；pygments Syntax 主题。
- 执行基线：提交 `e42ee93f`，分支 `feat/sub_agent`，开始时工作区干净。涉及
  源文件：theme.py 119、prompt.py 760、adapter.py 2093、input_app.py 903、
  screens/replay.py 222（austere/tui 合计 11184 行）。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out DIR`，153 场景 303 产物；
  快照外另建样式表基线：两张样式表（`PROMPT_STYLE.style_rules` 45 条 +
  `ATELIER_THEME.styles` 合并表 190 键）dump 为 JSON 备比对。pytest items：
  `tests/tui` 703、全仓 2591。
- 依赖决策：不依赖 D1–D16 待裁决项。计划期经用户裁决三项（2026-08-14）：
  ① S8 保留 menu.\*/wizard.\* 两族类名、值由 style.py 共享常量单一派生，
  类名是否合并留给 9D/10；② C6 的具名 ANSI 色原值 token 化入 PALETTE
  （`control_` 前缀 + prompt_toolkit 专用注释），是否转 truecolor 登记为
  新决策 D17 归阶段 5；③ C1 改 rich 侧，`prompt` → `user_message.prompt`。
  裁决 ③ 的前提经库源码核实：prompt_toolkit 3.0.52
  `PromptSession._get_prompt()` 把整条 message 隐式包进 `class:prompt`
  （adapter 的 muted label 因此继承其 bold），pt 侧 key 属库侧消费、不可
  改名——阶段 2「库侧消费」判据在样式改名上同样成立。
- 修改文件：新增 `austere/tui/controls/__init__.py`（12）、
  `austere/tui/controls/style.py`（108）。移动：PROMPT_STYLE 定义
  prompt.py → controls/style.py（迁移即更新全部消费点，旧路径不保留，见
  「移动类附加」）。修改：theme.py（119→144）、prompt.py（760→677）、
  adapter.py（2093→2094）、input_app.py（903→904）、screens/replay.py
  （222，1 行）、tests/tui/test_prompt_toolbar_styles.py（337→349）；修改
  本台账。无删除。
- 消除的问题条目：
  - C1：rich 侧 `prompt` 改名 `user_message.prompt`，裸 `prompt` key 归 pt
    表独有。`rule` 经后检为同名**同义**（双侧均派生 `PALETTE["subtle"]`、
    语义同为分隔线），保留双侧定义，由守卫测试白名单显式接受——不变量 2
    禁止的是同名不同义。
  - C2：`#2a2622` 收进 `PALETTE["highlight_bg"]`，`user_message` 与
    `toolbar.chip.focused` 同 token 派生。
  - C3：diff 四底色 + highlight 底色全部入 PALETTE，theme 覆盖表零内联 hex。
  - C5：shimmer 两端点入 PALETTE（`shimmer_base`/`shimmer_peak`），adapter
    与 pulse 同法 `Color.parse(...).get_truecolor()` 派生（端点等值经断言
    实测）。
  - C6（按裁决 ② 的口径）：样式表不再手写任何颜色，三个具名 ANSI 色收进
    `control_*` token；两套颜色词汇在 token 层的并存是显式登记的残留
    （D17，遗留风险）。
  - S8：menu.title/selected 与 wizard.title/active 同派生 `_CONTROL_FOCUS`，
    menu.item/hint 与 wizard.item/hint 同派生 `_CONTROL_QUIET`，定义只剩
    一份；类名双族保留（裁决 ①）。
- 建立的不变量：不变量 1 的颜色部分——austere/tui 除 theme.py 外零颜色
  字面量，由 grep 复核守住（仅人工步骤，登记遗留风险）；不变量 2——新增
  守卫测试 `test_style_sheets_share_no_conflicting_key_names`（两表 key 名
  交集 ⊆ {muted, rule} 且交集 key 双侧派生同一 token）。
- 快照结果：纯重构，零差异——`diff -r` 153 场景 303 产物严格零差异（在
  ruff format 后的最终代码态复核）。快照对 pt 样式的**颜色**变化盲
  （.fragments 只序列化类名、grid 只有字符），等价性另由样式表 dump 比对
  补证：pt 表 45 条逐字节相等；rich 合并表唯一差异 = `user_message.prompt`
  新增（值同 `#6a655d`）+ 裸 `prompt` 回落 rich `DEFAULT_STYLES` 空样式
  （本仓已无渲染路径读它）。
- 文件规模：本阶段新文件最大 style.py 108 行；adapter.py 2094 为既有超
  阈值文件（本阶段 +1 行，拆分归 9D）；无已拆分文件回长。
- 测试变更：`test_input_arrow_white_history_arrow_dim` 改写——rich 侧断言
  从合并表 `styles["prompt"]` 改为覆盖表 `THEME_STYLES["user_message.prompt"]`
  并新增「rich 不再覆盖裸 `prompt`」断言（C1 的正向守卫）；PROMPT_STYLE
  import 路径 prompt → controls；新增
  `test_style_sheets_share_no_conflicting_key_names`（不变量 2）。无因外观
  变更而更新的测试（纯重构，零外观差异）。
- 验证：`uv run pytest tests/tui` → 701 passed, 3 skipped（collected
  703→704）；`uv run pytest` → 2589 passed, 3 skipped（collected
  2591→2592）；`uv run ruff check .` → All checks passed；
  `uv run ruff format --check .` → 582 files already formatted。grep 复核：
  austere/tui 除 theme.py 外 `#RRGGBB` 与 ansi 具名色字面量零残留（adapter
  运行期计算的 `fg:#…` f-string 不属字面量）；`austere.tui.prompt` 路径下
  PROMPT_STYLE 零引用；`style="prompt"` 零残留；adapter 零裸 RGB 元组。
- 边界检查：`git status` 仅 6 个 `austere/tui/` 源文件（含新增 controls/）、
  1 个测试文件与本台账，core/app 零改动；/tmp 快照与样式表 dump 产物已
  删除，无临时脚本、无调试文件。
- 移动类附加：与 2B 的「原地拆包 + facade 保既有路径」不同，本次是跨文件
  迁移且旧 import 路径**刻意不保留**——阶段目标即 prompt.py 卸下样式表
  职责，且 `austere/tui/` 之外零导入方（计划期核实）、公开 SDK 不含该
  符号，无兼容面需要维持。新路径经 `austere.tui.controls` 包门面再导出，
  可用性由 3 个消费模块 + 1 个测试文件的实际 import 与全套测试通过验证；
  旧路径零引用由 grep 复核。未移动测试文件，node ID 守恒不适用。
- 已处理问题：
  - 样式表 dump 脚本首版把字符串 key 当元组 `" ".join`，before.json 的键
    被逐字符拆开——经 `git stash` 回基线以修正脚本重新生成后再比对（快照
    基线不受影响）。
  - rich `Theme(inherit=True)` 把 `DEFAULT_STYLES`（自带 `prompt` 等，
    合并后 190 键）并进 `.styles`，从合并表分不出本仓覆盖了什么——覆盖表
    提为具名常量 `THEME_STYLES`，不变量 2 守卫与 C1 断言改在覆盖表上做；
    合并表中裸 `prompt` 回落库默认空样式的事实如实入「快照结果」。
  - 计划期探查把 `selected` 误判为死样式（本仓无 `class:selected` 发出
    点）——按阶段 2「库侧消费」判据复核推翻（`HighlightSelectionProcessor`
    由 BufferControl 默认注入并发出该 class），保留不动。
  - ruff format 重排 theme.py 注释——格式化后复跑样式 dump 比对并重新生成
    快照，均维持零差异/预期差异集。
- 偏差：无——按批准计划执行；`THEME_STYLES` 具名常量是计划「断言针对
  覆盖表」的实现方式。
- 遗留风险：
  - token 层并存两套颜色词汇（truecolor hex 与 pt 具名 ANSI 色），
    `control_*` 对 rich 不可解析——已注释声明，D17（阶段 5）裁决是否统一；
    裁决前新增 rich 样式不得引用 `control_*`。
  - 不变量 1 的颜色部分目前只有 grep 人工复核，无 meta-test 自动守门
    （阶段 12 补不变量检查时应含「theme.py 外零颜色字面量」）。
  - adapter 面板行借用 `class:menu.marker`（两处）——命名与用途错位与 C8
    同族，归阶段 5/10；本阶段值未动。
  - pygments Syntax 主题 `ansi_dark`（blocks/result、blocks/diff、
    tools/renderers/execution、markdown/document 共 5 处）的颜色来自库侧
    主题，不在 PALETTE 覆盖范围——「PALETTE 覆盖全部颜色」的口径是本仓
    定义的颜色。
  - menu.\*/wizard.\* 类名双族保留、值同源——若 9D/10 合并类名，wizard
    测试的样式白名单与 .fragments 快照会一并变化，属该阶段预期改动面。
- 下一阶段：阶段 5（语义色板归一，外观变更）。开始前需裁决 D8、D9、D17
  （及 C4、C7–C10 对应的取向），在其基线 commit 现场生成快照；色板值改动
  应全部经 PALETTE 单点调整。

### 阶段 5：语义色板归一

- 日期：2026-08-14。
- 状态：已完成。
- 类别：外观变更。
- 范围：accent / warning / tool 的角色与用法对齐。C7/C8——「进行中」的语义色
  收敛为 tool 蓝：任务面板 `[>]` 由 accent 改 tool 蓝，其借用的
  `toolbar.spinner` 名字还给真 spinner（`[>]` 改名 `toolbar.running`，
  `toolbar.spinner.dim` 改名 `toolbar.spinner`、值 subtle 不变）；后台面板
  选中光标脱离 `menu.marker` 借名、得到自有 key `toolbar.cursor`（同派生
  `_CONTROL_FOCUS`，零外观差异）；删零消费死 key `toolbar.canceled`。C4——
  `diff.hunk` 改名 `diff.gap`、值 `yellow bold` 改 muted，删
  `PALETTE["diff_hunk"]`（摸底核实该 key 渲染的是跳段/省略的 `⋮`，`@@` 头在
  解析期即被丢弃从不渲染，名实一并修正）。C9——hash 摘要 accent → body
  （D9）。C10——/messages 标签与回放段头两处 summary warning → muted。
  D17——`control_*` 三 token 统一 truecolor。明确不做：D8 相关一切代码
  （裁决为保留轮换）；任何字形改变（`[>]`/`●`/spinner 帧不动，ASCII 约束
  未触碰）；update_file 预览的 `N occurrences` warning（后检结论见「已处理
  问题」）；/runs 与 /messages 的 summary 形态差异（登记观察）；markdown
  主题（阶段 6）；menu/wizard 类名合并（9D/10）；events/display 随机实现
  统一（阶段 9）；新增快照场景；pygments 主题；core/app 一切。
- 执行基线：提交 `3909c7ef`，分支 `feat/sub_agent`，开始时工作区干净。涉及
  源文件：theme.py 144、controls/style.py 108、adapter.py 2094、
  blocks/diff.py、tools/renderers/utility.py、screens/listings.py、
  screens/replay.py。快照基线 `uv run python -m tests.helpers.tui_snapshot
  --out DIR`，153 场景 303 产物；样式表基线（阶段 4 双证据协议）：
  `PROMPT_STYLE.style_rules` 45 条 + `THEME_STYLES` 覆盖表 57 键 dump 为
  JSON。pytest items：`tests/tui` 704、全仓 2592。
- 依赖决策：D1（2026-08-13 已裁决：删 key、stderr 不着色——本阶段未回访，
  如实注记）；D8、D9、D17 及 C4/C7/C10 的取向经用户裁决（2026-08-14，
  D8/D9/D17 见决策表；C4=改 muted + 改名 diff.gap；C7=蓝 + 灰锚点，即
  `[>]` 改 tool 蓝、spinner 字形保持 subtle 灰并登记为非语义锚点；
  C10=muted）。C8 的改名方向（名实相符 + 面板光标自有 key）随 C7 裁决落地，
  未单独登记决策。
- 修改文件：修改 7 个 `austere/tui/` 源文件（theme.py 144→147、
  controls/style.py 108→114、adapter.py 4 处单行类名引用、blocks/diff.py、
  tools/renderers/utility.py、screens/listings.py、screens/replay.py 各
  1 行）、5 个测试文件（test_prompt_toolbar_styles.py 349→375、
  test_input_app_exec_region.py 3 行；提交前评审轮追加
  test_tool_renderers_utility_tools.py 119→127、
  test_renderer_static_screens.py 85→98、
  test_renderer_replay_history.py 291→306）；新增
  tests/helpers/tui_styles.py（17，`fg_sgr` 共享断言辅助）；修改本台账。
  无删除/移动文件。
- 消除的问题条目：
  - C4：`diff.hunk` → `diff.gap`（muted），PALETTE 删 `diff_hunk`；配合
    D17 后全色板 ANSI 具名色清零。
  - C7（按「蓝 + 灰锚点」口径）：「进行中」的语义色唯一为 tool 蓝——任务
    面板 `[>]`（toolbar.running）与面板 `●` 脉冲同色；spinner 字形保持
    subtle 灰，在 style.py 注释与本记录登记为非语义锚点（扫光文字才是
    进行中信号）。
  - C8：`toolbar.spinner` 名实归位（真 spinner 持有该名，`[>]` 改
    `toolbar.running`）；面板选中光标由借名 `menu.marker` 改自有
    `toolbar.cursor`；顺带删零消费死 key `toolbar.canceled`（阶段 2 死样式
    判据复用：全仓零引用且非库侧发出的 class）。
  - C9：hash 摘要 accent → body；accent 的 rich 消费面只剩非交互静态标记
    （横幅左线、/help key 列、/messages user/artifact 标签），theme.py
    docstring 固化 D9 边界。
  - C10：/messages 标签与回放段头两处 summary warning → muted（与 eviction
    同族的上下文管理产物）。
  - I6（经 D8）：随机轮换裁决为保留、登记为有意设计，问题条目以「保留」
    关闭；零代码改动。
- 建立的不变量：不变量 1 的颜色部分推进——PALETTE 单一 truecolor 词汇
  （ANSI 具名色清零），由 `test_palette_has_no_ansi_named_colors` 守住；
  「进行中」语义色唯一 + C8 旧名清零 + cursor 派生自共享 focus 常量，由
  `test_live_region_running_marker_is_tool_blue_and_spinner_stays_dim`
  守住；diff.gap 归属 muted 且旧名清零，由
  `test_diff_gap_marker_is_muted_not_warning` 守住；C9/C10 三个消费点的
  样式由 `test_hash_text_digest_is_plain_body_not_accent`、
  `test_messages_summary_label_is_muted_not_warning`、
  `test_replayed_summary_heading_is_muted_not_warning` 守住（提交前评审
  轮补，见「已处理问题」）。
- 快照结果：外观变更。15 个场景各 1 件产物差异（其余 138 场景零差异），
  逐条对应 4 项裁决（多对一，显式）；无无法对应决策的差异：
  - C9（2 件 .ansi）：`tools/tool-hash-text`、`approval/generic-hash-approve`
    （摘要行 `#e88a6a` → 默认前景）。
  - C10（3 件 .ansi）：`screens/messages`、`replay/memory-replay`、
    `replay/event-backed-notice-and-plan`（summary `#dcb870` → `#a8a39a`；
    第三个场景计划期预期集漏列，实测差异仍精确对应 C10，无账外内容）。
  - C7/C8（1 件 .fragments）：`live/task-panel-rows`（`[>]` 类名
    toolbar.spinner → toolbar.running）。
  - C8（9 件 .fragments）：7 个 `live/exec-*`（spinner 类名去 `.dim`
    后缀）+ `live/chip-shell-panel`、`live/chip-subagent-panel`（光标类名
    menu.marker → toolbar.cursor）。
  - 快照盲区按双证据协议补证：pt 表 dump 差异 = D17 值变 12 key + C7 值变
    1 key（toolbar.spinner accent→subtle 系改名所致的值易位）+ C8 改名/
    新增/删除 4 key；rich 覆盖表 dump 唯一差异 = diff.hunk→diff.gap（C4）。
    逐项对账无账外条目。
  - C4 无快照见证（登记）：探查期认定 `tools/special-write-file-diff-capped`
    覆盖 `⋮`，实测该场景与全部 303 件基线产物均不含 `⋮`（探查误判）；C4 由
    `test_tool_renderers_write_file.py` 的 `⋮` 行为断言 + 新样式守卫 +
    rich 表 dump 共同见证。
- 文件规模：本阶段最大改动文件 adapter.py 2094 行（既有超阈值，属 9D
  范围，本阶段仅 4 处单行改动）；其余均远低于阈值；无已拆分文件回长。
- 测试变更：
  - test_prompt_toolbar_styles.py：4 处 `"ansiwhite"` 字面量断言改
    `PALETTE["control_bright"]`（D17；断言口径从具名色字面量升级为 token
    派生）；新增 3 项样式表守卫（见「建立的不变量」）。cursor 守卫经提交
    前评审改为断言 `_CONTROL_FOCUS`（派生意图）而非与 menu.marker 恒等
    （过渡事实）——面板不是菜单，两者后续可独立取色。
  - test_input_app_exec_region.py：spinner 类名断言 `toolbar.spinner.dim` →
    `toolbar.spinner`（C8），注释同步 C7 口径。
  - 提交前评审轮补 3 项消费点守卫（此前 C9/C10 改回 accent/warning 全套
    仍绿）：test_tool_renderers_utility_tools.py 结构断言摘要 Text 的
    style == "body"；test_renderer_static_screens.py 与
    test_renderer_replay_history.py 各以 `export_text(styles=True)` 断言
    summary 标签/段头带 muted 的 SGR 且无 warning 的 SGR（回放侧走
    `append_summary` → `build_replay_view` 公共路径）；`fg_sgr` 辅助被两个
    文件消费，按 AGENTS.md 共享辅助口径落 `tests/helpers/tui_styles.py`。
  - 其余零改动而绿：task panel 测试只断言 `[>]` 字形文本不断言类名。
- 验证：`uv run pytest tests/tui` → 707 passed, 3 skipped（collected
  704→710）；`uv run pytest` → 2595 passed, 3 skipped（collected
  2592→2598，+6 为新增守卫）；`uv run ruff check .` → All checks passed；
  `uv run ruff format --check .` → 583 files already formatted（+1 为新增
  测试辅助）。grep 复核：
  样式表与 PALETTE 层的 ANSI 具名色字面量零残留（pygments `ansi_dark`
  代码高亮主题不属此口径——5 处消费点的高亮色仍随终端调色板浮动，属
  「明确不做」排除的 pygments 范围，阶段 4 遗留风险已登记）；
  `toolbar.spinner.dim` / `diff.hunk` / `diff_hunk` / `toolbar.canceled`
  源码零残留（仅测试负向断言引用其名）；`class:menu.marker` 仅剩
  prompt.py 选择菜单正主；`style="accent"` 仅剩三处裁决保留的静态标记。
- 边界检查：`git status` 仅 7 个 `austere/tui/` 源文件、5 个测试文件、
  1 个新增测试辅助（tests/helpers/tui_styles.py）与本台账；core/app 零
  改动。/tmp 快照与样式表 dump 产物已删除，无临时脚本、无调试文件。
- 已处理问题：
  - 探查报告两处误差经实测更正：① 称 special-write-file-diff-capped 是
    唯一产出 `⋮` 的场景——实测全部快照产物均无 `⋮`，C4 如实登记为无快照
    见证；② `replay/event-backed-notice-and-plan` 含 summary 段头、计划期
    预期差异集漏列——实测差异精确对应 C10，补入对应表。
  - warning 的 `N occurrences` 用法（tools/renderers/filesystem.py，
    update_file 预览的多处替换计数）后检结论：审批预览期的注意力提示，属
    warning「预算与判定中间档」的合法用法，保留不动——与 C9/C10 的「角色
    溢出」不同类。
  - 提交前评审（commit 被拦下）三项发现，逐条实测确认后处置：① minor
    「C9/C10 三个消费点零回归守卫」成立——`_render_to_text` 用
    `export_text()` 丢弃样式、全测试面无 print_messages /
    `_print_replayed_summary` 引用、快照产物不入库，把三处改回
    accent/warning 全套仍绿——补 3 项消费点守卫（见「测试变更」）；② nit
    「cursor 断言钉 menu.marker 恒等是过渡事实、与『面板不是菜单』的注释
    意图相悖」成立——改断言 `_CONTROL_FOCUS`；③ nit「验证段『austere/tui
    ANSI 具名色零残留』措辞过宽——pygments `ansi_dark` 5 处消费点
    （blocks/result ×2、blocks/diff、renderers/execution、
    markdown/document）的高亮色仍随终端调色板浮动」成立——结论限定为
    样式表与 PALETTE 层。
- 偏差：无——按批准计划执行；预期差异集的两处出入（上条 ①②）均在计划
  内置的「实施后逐条核对」步骤中消化，未产生计划外改动。
- 遗留风险：
  - C4 的 `⋮` 渲染无快照场景覆盖（多 hunk 与 capped 两条 gap 路径均不在
    场景集的实际输出中），仅行为测试 + 样式守卫兜底；后续补 diff 场景时
    应含真正产出 `⋮` 的 fixture。
  - `control_*` 与 shimmer_peak/warning/subtle 同值不同角色（D17 裁决保留
    独立 token）——改其中一个值时需自觉判断是否连动，无机器守卫。
  - `/runs` 的 summary（muted key + body 值）与 `/messages` 的 summary
    标签形态不同源，属屏幕语法差异，登记观察（阶段 8/10 slash 屏语法归属
    时顺带审视）。
  - `pending.marker` 与 `selected` 仍为 accent（D9 裁决保留，人类输入面），
    两者均无快照场景覆盖（阶段 1 已登记的缺口）。
  - spinner 灰锚点是口径豁免——「进行中单一颜色」的验收以「语义色唯一为
    tool 蓝」成立，spinner 字形与 shimmer 扫光为非语义装饰；口径已写入
    style.py 注释，翻案须经新决策。
- 下一阶段：阶段 6（markdown 主题闭合，外观变更）。开始前需裁决 D2
  （h1–h6 层级）与 D3（斜体/链接样式），在其基线 commit 现场生成快照；
  C11 的 rich 遗留默认（`s`/`kbd`/`list`/`h7` 等）需在计划期重新精确摸底。

### 阶段 6：markdown 主题闭合（C11、D2、D3）

- 日期：2026-08-14。
- 状态：已完成。
- 类别：外观变更。
- 范围：markdown 主题的层级、强调、链接与 rich 遗留默认闭合。D2——h1 加
  下划线成两级标题口径。D3——链接文字加 underline，斜体裁决保留压平。
  C11 收尾——`markdown.kbd` 归行内代码族（消除 rich 默认 bold
  bright_yellow 的 ANSI 具名色泄漏）、`markdown.s`/`markdown.paragraph` 钉
  rich 默认原值（零外观变化）、`markdown.link` 与 link_url 同值只为词汇
  一致（hyperlinks=False 路径本仓无消费点）；四个不可达死默认不 cargo-cult
  覆盖，由闭合守卫按集合相等钉住。明确不做：em 恢复 italic（D3 裁决保留
  压平）；标题语法前缀显层级方案（D2 未选）；新增快照场景（`<kbd>` 无见证
  如实登记，保 A/B 可比）；pygments `code_theme="ansi_dark"`（既有口径在
  PALETTE 层之外）；block_quote/hr/table 现状（已覆盖、非泄漏、无裁决
  要求）；core/app 一切。
- 执行基线：提交 `6cb253a3`，分支 `feat/sub_agent`，开始时工作区干净。涉及
  源文件：theme.py 147。快照基线 153 场景 303 产物 +
  `THEME_STYLES`（57 键）dump JSON（本阶段改动全在 rich 侧，`.ansi` 对
  颜色/属性可见，无阶段 5 的 pt 盲区；dump 作双证据）。pytest items：
  全仓 2598。依赖版本：rich 15.0.0、markdown-it-py 4.2.0（不可达结论以
  此版本源码为据）。
- 依赖决策：D2、D3 与 kbd 归宿均经用户裁决（2026-08-14；D2/D3 见决策表；
  kbd = 行内代码族，与 `markdown.code` 同值——键位是字面输入串，未单独
  编号）。
- 修改文件：austere/tui/theme.py（147→164）、tests/tui/test_markdown.py
  （245→286）；修改本台账。无删除/移动文件。
- 消除的问题条目：
  - C11（计划期重新摸底修正原登记后闭合）：可达泄漏实为 `kbd`（`<kbd>`
    字面 HTML → bold bright_yellow，实测复现 `\x1b[1;93m`）、`s`
    （`~~删除线~~` → strike，parser 已 enable strikethrough）、`paragraph`
    （none，无害）三项；原登记的 `list`（cyan）与 `h7` 是本版本 rich 零
    消费的死默认（`h7`：markdown-it 把 7 个 `#` 解析为普通段落，实测
    验证；`list`/`text`/`h1.border`：rich 源码 grep 零消费）。可达三项
    全部钉入 THEME_STYLES，kbd 按裁决归行内代码族；不可达四项入闭合守卫
    的例外清单。
  - D2 维度：h1 `bold` → `bold underline`，h2–h6 维持 bold——两级口径
    （章级/节级）写入 theme.py 注释。
  - D3 维度：`markdown.link_url` `default` → `underline`（活 key）、
    `markdown.link` 同步；`markdown.em`/`emph` 维持 `default`，em 维度以
    「裁决保留压平」关闭并在 theme.py 注释登记理由（CJK 斜体不可靠）。
- 建立的不变量：markdown 主题闭合由
  `test_rich_markdown_defaults_have_no_uncovered_leak` 两层守住——集合
  相等（rich 默认表的 markdown.* 键与 THEME_STYLES 覆盖面的差集恒等于四
  个不可达死默认 `h1.border`/`h7`/`list`/`text`）抓「rich 升级给默认表
  新增 key」；渲染证据（无序列表 + 7 个 `#` 的文档无色、无 dim/italic）
  抓「rich 恢复消费既有死默认」中会现形的一类——`h7`（dim italic）复活
  即红；`list`（cyan）被 `markdown.item`/`item.bullet` 的 default 钉扎
  中和，复活与否均无视觉影响（守卫抓不到也无需抓）；`text`/`h1.border`
  默认 none 复活也无泄漏（两层结构与此处口径系提交前评审两轮修正，见
  「已处理问题」）；h1 两级口径由
  `test_markdown_headings_are_two_tier_h1_underlined` 守住；kbd 代码族 +
  s strike 由 `test_markdown_kbd_joins_inline_code_family_and_strike_is_pinned`
  守住（值断言 + 渲染断言）；「下划线恰好出现在 h1 与链接」的行内全貌由
  改写后的 `test_compact_markdown_inline_styles_match_adjudicated_theme`
  守住。三条新守卫经红测验证（临时回退 h1/kbd/link_url 值 → 3 failed，
  恢复 → 全绿）。
- 快照结果：外观变更。8 个场景各 1 件 `.ansi` 差异（其余 145 场景零差异；
  `.txt` 栅格与 `.fragments` 全程零差异——纯样式无字符变化），逐条对应
  2 项裁决，无账外差异：
  - D2（7 件）：`markdown/headings-h1-h6`（`标题层级 h1` SGR `1`→`1;4`，
    h2–h6 行原样）、`markdown/stream-chunk-step3`、`stream-chunk-whole`
    （`# 阶段结论`）、`approval/exit-plan-mode-approve`、
    `tools/tool-exit-plan-mode`、`replay/event-backed-notice-and-plan`
    （PLAN_DOCUMENT 的 `# 计划`）、`screens/summary`（摘要文本首行
    `# 会话摘要`——计划期预期集漏列，实测差异精确对应 D2，补入对应表）。
  - D3（1 件）：`markdown/emphasis-and-links`（`链接文字` SGR `39`→`4`；
    同一行内斜体 39、删除线 9、行内代码原样，佐证 em 压平与 s 钉扎零
    变化）。
  - 双证据：`THEME_STYLES` dump 差异恰为 6 条——h1、link、link_url 值变 +
    kbd/s/paragraph 新增，与裁决一一对应，无账外键。
  - kbd 无快照见证（登记）：303 件产物无 `<kbd>` 场景，守卫落在单元测试
    的渲染断言；本阶段不新增场景保 A/B 可比。
- 文件规模：theme.py 164、test_markdown.py 286，均远低于阈值；无已拆分
  文件回长。
- 测试变更：
  - `test_compact_markdown_uses_plain_inline_styles` 改写为
    `test_compact_markdown_inline_styles_match_adjudicated_theme`：原
    「全程无 underline」断言随 D2/D3 失效，升级为正断言「underline 恰好
    出现在 {Heading, link} 两个片段」；无 italic、仅行内代码有色、无
    bgcolor 三条口径保留（「仅行内代码有色」从计数宽断言收紧为逐片段
    精确断言）。
  - 新增 3 项守卫（见「建立的不变量」）。
  - 其余零改动而绿：`preserves_link_style_across_cjk_wrap` 只断言 .link
    属性，兼容新增 underline；fenced-code / table 测试的文档不含 h1 与
    链接。
- 验证：`uv run pytest` → 2598 passed, 3 skipped（collected 2598→2601，
  +3 为新增守卫）；`uv run ruff check .` → All checks passed；
  `uv run ruff format --check .` → 583 files already formatted。grep
  复核：`bright_yellow` 样式值全仓零引用（仅 theme.py 与测试的注释提及
  这段来历）；快照 A/B `diff -r` 与 THEME_STYLES dump 对账如上。
- 边界检查：`git status` 仅 theme.py、test_markdown.py 与本台账；core/app
  零改动。/tmp 快照与 dump 产物已删除，无临时脚本、无调试文件。
- 已处理问题：
  - `markdown.paragraph` 首版钉了 `"default"`，快照 B 多出 11 件账外
    `.ansi` 差异——rich 里 `"default"` 是显式默认前景（每个段落包一层
    SGR 39），与 `"none"`（空样式、零 SGR）不同；改钉与 rich 默认逐字
    相同的 `"none"` 后账外差异清零，theme.py 注释登记这一区别。
  - 计划期预期差异集漏列 `screens/summary`（/summary 屏的摘要文本以
    `# 会话摘要` 开头）——实测差异精确对应 D2，补入对应表，无账外内容。
  - 提交前评审（commit 被拦下）四项发现，逐条实测确认后处置：① minor
    「闭合守卫抓不到恢复消费类回归」成立——守卫三个输入全为 key 存在性
    信息，模拟恢复消费 `markdown.list` 时差集不变、守卫照绿——补第二层
    渲染证据（见「建立的不变量」），并收窄测试注释/theme.py 注释/本记录
    三处「恢复消费时守卫失败」的过度宣称；② nit「`not unreachable &
    ours` 无独立失败路径」成立（unreachable ⊆ rich_defaults 实测为真，
    交集非空时相等断言先挂）——删除该行；③ nit「kbd 测试 by_text 字典
    同文本片段互相覆盖」成立（当前 fixture 无重复文本、断言力完整，属
    健壮性隐患）——改 (text, style) 列表；④ nit「markdown.link 零消费」
    属实且注释已如实登记，无需改动——实测 hyperlinks=False 形态为
    `文字 (URL)` 且括号内 URL 同带下划线，补入「遗留风险」备忘。
  - 评审残留轮（① 的修正本身被复核出措辞仍过强）：渲染证据宣称 `list`
    （cyan）复活「在此现形」不成立——列表文本上 `markdown.item`/
    `item.bullet` 已钉 default（显式默认前景），实测以样式相加与
    `rich.styled.Styled` 外层包裹（rich 施加外层样式的常规路径）两种
    方式模拟复活，片段均维持 default、无色断言照过；即 list 复活守卫
    抓不到、但也被 item 层钉扎中和为无视觉泄漏，属措辞过强而非外观
    风险，三处口径（测试注释、theme.py 注释、本记录）收窄为「渲染证据
    抓 h7 类会现形的复活」。`h7` 一腿实测成立：`####### 深层标题` 当前
    渲染为样式 None 的普通段落片段（被过滤器丢弃、非空断言由列表半句
    独自承担，已在测试注释注明），一旦变成 dim italic 标题即刻红。
- 偏差：无——按批准计划执行；paragraph 钉值的口径修正与预期集漏列均在
  计划内置的「实施后逐条核对」步骤中消化，未产生计划外改动。
- 遗留风险：
  - `<kbd>` 与 `~~删除线~~` 无快照场景（仅单元守卫兜底）；后续扩场景时
    emphasis 族可补 `<kbd>` fixture。
  - `markdown.link` 本仓无消费点（hyperlinks=True 恒成立），同步 underline
    只为词汇一致；未来引入 hyperlinks=False 调用时其「链接文字 +
    括号 URL」形态需按 D3 重新审视（实测该形态下括号内 URL 也带下划线）。
  - h1 下划线依赖终端 underline 支持（主流终端均支持，CJK 下划线渲染
    正常）；h2–h6 仍同貌是 D2 两级口径的既定取向，翻案须经新决策。
  - 闭合守卫的不可达例外清单以 rich 15.0.0 源码为据；rich 升级新增默认
    key 由集合相等抓住，恢复消费由渲染证据抓 `h7` 类会现形的复活——
    `list` 被 item 层 default 钉扎中和、恒无视觉影响（设计如此，非风险，
    登记备忘）。
- 下一阶段：阶段 7（字形与 gutter 语法统一，外观变更——T7、T8、S6、D4）。
  开始前需裁决 D4（live region 全 ASCII 还是全 Unicode）；
  `without_output_margin` + 手动重包的 9 处清零是其验收，计划期需摸底
  该 9 处清单的现状。

### 阶段 7：字形与 gutter 语法统一（T7、T8、S6、D4）

- 日期：2026-08-14。
- 状态：已完成。
- 类别：外观变更。
- 范围：S6——marker/margin 升为 `AustereConsole.print` 的一等参数，9 处
  逃逸/重包清零，`without_output_margin` 消亡，`OutputMargin` 构造收归
  console.py。T8/D4——废除 `_TASK_PANEL_GLYPHS` 的 ASCII-only 规则，任务
  面板并轨 transcript 的 turn-marker 词汇。T7——wizard 进度点换 wizard
  专用字形对，`●` 归还 transcript 块头单义。附带 token 归一：死 key
  `GLYPHS["spinner"]`（"dots"，零消费诱饵）换成真被消费的
  `spinner_frames`（adapter 盲文帧字面量收归）；wizard 手拼 `─` 与提交
  清单 `✓` 接线既有 token（零外观变化）。明确不做：live region ASCII 化
  （D4 未选）；删进度点留计数方案（T7 未选）；wizard 其余字面量
  （`☑`/`☐`/`◉`/`▌`/`⚠`、`←→`/`↑↓` 提示——I2/后续阶段）；
  `_NO_VERTICAL_PANEL_BOX` 死常量（clean 域，观察登记）；status row 的
  `━`/`─` gauge（D4 后整个 live region 同规，无需原注释的例外条款）；
  D15 的省略号 ASCII 预案（不触发）；core/app 一切。
- 执行基线：提交 `5ce0cdae`，分支 `feat/sub_agent`，开始时工作区干净。
  涉及源文件：console.py 142、theme.py 165、adapter.py 2094、events.py
  1704、display.py 568、prompt.py 677、screens/banner.py 81、
  screens/notices.py 129、screens/replay.py 222。快照基线 153 场景 303
  产物（`uv run python -m tests.helpers.tui_snapshot --out …`）+
  GLYPHS（14 键）dump JSON 双证据。pytest items：全仓 2601。
- 依赖决策：D4 已裁决（2026-08-14，全 Unicode，见决策表——面板映射
  `✓`/`◐`/`○` 随裁决一并确认）。T7 解法经用户裁决（2026-08-14，未单独
  编号）：进度点换字形对 `◆`/`◇`（保留逐题点阵；未采纳「删点留计数」的
  推荐方案）。
- 修改文件：修改 austere/tui/{console,theme,adapter,events,display,
  prompt}.py 与 screens/{banner,notices,replay}.py、tests/tui/
  {test_console,test_task_panel,test_prompt_question_wizard,
  test_approval_exit_plan_mode}.py，另有评审轮触及的
  tests/tui/{test_tool_renderers_bash_result,test_prompt_toolbar_styles}.py
  （仅注释）；修改本台账。无新增/删除/移动文件。
- 消除的问题条目：
  - S6：margin 只剩一套机制。5 处纯顶格（turn 完成行、banner、replay
    用户行、error/info）→ `print(x, margin=False)`；3 处逃逸+重包
    （工具块 ●、流式 markdown 首块 ●、wake 气泡 ●）→
    `print(x, marker=…, marker_style=…)`；adapter 审批面板改存未包裹的
    Group，`panel_bullet_style` 线程化到四个消费点（scrollback 打印、
    capture 成 pt 头、决策后两处 `_print_tool_renderable`），每处在打印
    时经 marker 参数带 ● 头。`without_output_margin` 与
    `_output_margin_disabled` 计数器删除。
  - T8：ASCII-only 规则废除（D4）。面板 `[x]`/`[>]`/`[ ]` →
    `GLYPHS["done"/"running"/"pending"]`（`✓`/`◐`/`○`），主体列随定宽
    标记 4→2 cell 左移 2 列；ASCII 理由注释删除，换 D4 裁决注释；
    `subject_indent` 从硬编码 `+ 4` 改按字形 cell 宽计算
    （`_TASK_PANEL_GLYPH_CELLS` 取 max，字形宽度不一时对不齐立刻可见）。
  - T7：wizard 进度点 `●`/`○` →
    `GLYPHS["wizard_step_current"/"wizard_step"]`（`◆`/`◇`）；`●` 全
    wizard 清零，回归 transcript 块头单义。
- 建立的不变量：
  - margin 单一机制：margin/marker 是 print 一等参数，逃逸上下文管理器
    不复存在（API 删除即守卫——回退必须重新引入符号，藏不住）；marker
    的三条约束（恰一个 renderable、与 margin=False 互斥、拒绝已包裹的
    OutputMargin/Control——普通路径的静默防双包在 marker 路径改为显式
    ValueError，两份 margin 指令冲突时静默任何一边都藏 bug）由
    test_console 三条 ValueError 用例守住；顶格与 marker 形态由改写后的
    test_console 及既有 exact-output 断言（如
    `test_info_status_prints_without_transcript_margin`）守住。
  - `set_console` 契约收紧为 AustereConsole（标注 + 装入时 isinstance
    检查抛 TypeError，`get_console` 返回标注同步收紧）：渲染层普遍调用
    `print(margin=…/marker=…)`，旧的「任何 Console 皆可」容忍（原
    `without_output_margin` 的 isinstance 降级分支）已随逃逸机制消亡，
    错误在装入时现形而非推迟到第一次顶格打印。由
    `test_set_console_rejects_a_plain_rich_console` 守住。
  - 面板词汇并轨：`test_task_panel_glyphs_share_the_turn_marker_vocabulary`
    断言三态字形恒等于 GLYPHS 的 done/running/pending。
  - wizard 无 `●`：`test_wizard_renders_rule_progress_title_and_neutral_styles`
    增 `"●" not in text` 负断言。
  - 三条守卫经红测验证（临时回退面板 pending 字形 / wizard 当前题点 /
    print_info 的 margin=False → 分别 2/1/1 failed，恢复 → 全绿）。
  - 「`OutputMargin` 构造仅存 console.py」无自动守卫（评审 grep 兜底），
    登记遗留风险。
- 快照结果：外观变更。5 件产物差异（其余 148 场景零差异），逐条对应
  2 项裁决，无账外差异：
  - D4（2 件）：`live/task-panel-rows.fragments`（`[x] `/`[>] `/`[ ] `
    片段 → `✓ `/`◐ `/`○ `，样式类原样）、`live/task-panel-rows.txt`
    （同字形替换 + 主体列左移 2 列）。计划预期的「长标题截断点右移
    2 列」未现形——场景宽度下 in_progress 长标题在 A/B 均完整渲染
    （未触发截断），据实收窄（无账外内容）。
  - T7（3 件）：`live/wizard-single-grid.txt`、`wizard-multi-grid.txt`、
    `wizard-narrow-grid.txt`——均仅进度行 `●`→`◆`、`○`→`◇`
    （narrow 场景计划预期集漏列，实测差异精确对应 T7，补入对应表）。
  - S6 零差异即证据：其余全部场景逐字节相同（含全部 approval/tools/
    replay/markdown/screens/transcript 产物）——9 处迁移与面板 marker
    线程化逐字节等价的机器验证。
  - 双证据：GLYPHS dump 差异恰 4 行——`spinner: dots`（死 key）删除、
    `spinner_frames`/`pending`/`wizard_step_current`/`wizard_step`
    新增，与裁决及 token 归一一一对应，无账外键。
- 文件规模：adapter.py 2098（既有超阈值文件，本阶段 +4 行，拆分归阶段
  9D）；events.py 1690（既有超阈值，−14）；其余全部低于阈值（console.py
  163、theme.py 174、最大测试 test_task_panel.py 535）。无已拆分文件
  回长。
- 测试变更：
  - test_console.py（39→73）：逃逸上下文管理器用例随 API 消亡删除，改
    margin=False 用例；新增 marker kwarg 形态、marker 三条约束的
    ValueError 用例与 `set_console` 拒绝普通 Console 的用例；Control
    跳过与防双包不变量用例保留。
  - test_task_panel.py（518→535）：`[x]`/`[>]` 断言与「ASCII 对齐」注释
    改 GLYPHS token 断言（`…uses_fixed_width_markers…` 更名
    `…uses_glyph_markers…`）；新增词汇并轨守卫。
  - test_prompt_question_wizard.py（373→376）：`●`/`○` 断言改 GLYPHS
    `◆`/`◇`，新增 `●` 不在 wizard 的负断言。
  - test_approval_exit_plan_mode.py（167→169）：两处直接调用
    `_print_approval_decision` 的测试补 `panel_bullet_style=None`
    （签名扩参波及，非行为变化）。
  - test_tool_renderers_bash_result.py / test_prompt_toolbar_styles.py：
    仅注释修正（评审轮 ①③，见「已处理问题」），断言零改动。
- 验证：`uv run pytest tests/tui` → 716 passed, 3 skipped；
  `uv run pytest` → 2604 passed, 3 skipped（collected 2601→2607：
  console 净 +5、面板守卫 +1）；`uv run ruff check .` → All checks
  passed；`uv run ruff format --check .` → 583 files already formatted。
  验收 grep：`without_output_margin` 全仓 `.py` 零命中；`OutputMargin(`
  构造在 austere/ 内仅存 console.py；`_TASK_PANEL_GLYPHS` 无 ASCII
  字面量。快照 A/B `diff -r` 与 GLYPHS dump 对账如上。
- 边界检查：`git status` 仅 9 个 austere/tui 源文件、4 个 tests/tui
  文件与本台账；core/app 零改动。/tmp 快照与 dump 产物已删除，无临时
  脚本、无调试文件。
- 已处理问题：
  - 迁移后 events.py/display.py 的 `OUTPUT_MARGIN_COLUMNS` import 失去
    消费（ruff F401 两处），清除后重新生成快照 B 复核与清理前逐字节
    相同（import 清理渲染中性）。
  - 计划预期差异集漏列 `live/wizard-narrow-grid`（第三个 wizard
    场景）——实测差异精确对应 T7，补入对应表。
  - `_print_approval_decision` 扩参使两处直接调用的测试 TypeError——补
    `panel_bullet_style=None`；面板未包裹化后
    `_is_compact_tool_renderable` 的输入从 OutputMargin 变 Group（含非
    Text 子项），两者同返回 False，间距行为核实不变。
  - 提交前评审四项发现，逐条实测确认后处置：① minor「`set_console`
    类型契约失守」成立——旧 `without_output_margin` 有显式 isinstance
    降级分支刻意容忍普通 Console 替身，本阶段删容忍但签名/标注未收紧，
    普通 Console 装入后首次 `print(margin=…/marker=…)` 即 TypeError
    （实测复现），且 test_tool_renderers_bash_result.py 的「set_console()
    takes any Console」注释静默失效——收紧 `set_console`/`get_console`
    标注为 AustereConsole 并加装入时 isinstance 检查（TypeError 在装入
    时现形），改写该注释（测试真正守的无主题样式回退不受影响），新增
    拒绝用例；仓内安装点（conftest、快照 harness）均走 `create_console`，
    无波及。② nit「提交清单未答项 `'○'` 字面量」成立（同一表达式一半
    token 一半字面量）——接线 `GLYPHS["pending"]`（同字形，零外观变化，
    theme.py 注释补第二消费点）。③ nit「test_prompt_toolbar_styles
    注释仍写面板 `[>]`」成立——改 `◐`。④ nit「marker 路径无防双包
    守卫」成立——实测已包裹对象 + marker 渲染出 `● ● alpha` 双层
    margin；两份 margin 指令冲突，静默跳过任何一边都藏 bug，改为第三条
    ValueError 约束并新增用例（当前调用点全传新构造 renderable，无现行
    回归）。修复轮后以 stash 重做 A/B 快照对账：仍恰为同 5 件产物差异
    （②同字形、④不可达路径、①装载检查均渲染中性的机器验证）。
- 偏差：无——按批准计划执行；wizard-narrow-grid 漏列与截断点预测未现形
  均在计划内置的「以实测为准、逐条核对」步骤中消化，未产生计划外改动。
- 遗留风险：
  - 「`OutputMargin` 构造仅存 console.py」暂无自动守卫（评审 grep
    兜底）；若出现第二个「面板作为值」类调用点，届时考虑公开 marker 化
    构造器或补结构检查。
  - D4 接受了 legacy Win32 PowerShell fallback 字体宽度误判的风险（原
    ASCII-only 注释所防）；若实际出现面板漂移报告，翻案须经新决策，
    不得静默回退字形。
  - `○` 现有两处消费：`GLYPHS["pending"]` token（面板 pending 行 +
    提交清单未答项，评审轮 ② 后同源）与 wizard radio 未选字面量一处；
    同属「未/空」语义族，未逾 T7 所治的 `●` 两义口径，radio 字面量随
    wizard 字面量 token 化（后续阶段）统一裁量。
  - 观察登记（未在本阶段范围）：wizard 其余字面量
    （`☑`/`☐`/`◉`/`▌`/`⚠`、`←→`/`↑↓`）、`_NO_VERTICAL_PANEL_BOX`
    死常量（clean 域）、`format_subagent_action` 对子代理动作串的
    `→`/`✗` 透传进 live region。
- 下一阶段：阶段 8（块语法层收敛——S4、S5、S7、D10，混合类）。台账在
  阶段 0 即标注需拆为 8A 纯重构 / 8B 外观变更；开始前需完成拆分规划并
  裁决 D10（slash 屏与 `/messages` 是否并入 transcript 块语法），核心是
  三份「头行 + 截断正文 + 省略脚注」块实现（含 2B 补记的 `_capped_code`
  第四份）合一与间距单一协议。

### 阶段 8A：块装配层合一

- 日期：2026-08-14。
- 状态：已完成。
- 类别：纯重构。
- 范围：把「头行 + 可选正文体」的装配（连接符、块内空行、缩进）与省略脚注
  的文案生成各收成一处——`blocks/result.py` 的 `_block`/`_branch_row` 与
  `layout/counting.py` 的 `omitted_more_note`/`omitted_earlier_note`——各
  调用点逐处保留现有参数值。明确不做（相邻但刻意未碰）：钳制层的预算单位
  （12 源行 / 4 视觉行 / 6−2 视觉行）与脚注措辞统一、流式窗口硬切与
  `_ClampedOutput` 补 `…` 的行为归一、`_result_block` 的源行预算改视觉行、
  screens/ 的屏级空行并入惰性协议、slash 屏与 `/messages` 的语法落地（D10
  已裁决方向但落地属 8B）、`│` 与 `⎿` 两种块体形态及 `⎿` 的 0/2 两种缩进
  是否并轨、`Padding(Text(uri), (0,0,0,4))` 两处附属行、`adapter.py` 审批
  面板与 `banner.py` 的 `left_ruled`（非块语法消费点）、T10 复数写法、
  core/app 一切。
- 执行基线：提交 `c007d925`，分支 `feat/sub_agent`，工作区干净。涉及源文件
  17 个（`blocks/{__init__,result,clamp,diff}.py`、`layout/{__init__,counting,
  rules}.py`、`tools/base.py`、`tools/renderers/{execution,filesystem,
  interaction,plan,subagent,utility,web}.py`、`screens/notices.py`、
  `events.py`）；改动前行数：events.py 1690、tools/base.py 264、
  subagent.py 352、utility.py 264、web.py 213、filesystem.py 223、
  execution.py 237、plan.py 138、interaction.py 76、notices.py 118、
  result.py 90、clamp.py 165、diff.py 223、rules.py 150、counting.py 95。
  快照基线：`uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-8a-A`
  → 153 场景 / 303 产物。pytest collected：全仓 2607、`tests/tui` 719。
- 依赖决策：D10（slash 屏与 `/messages` 是否并入 transcript 块语法）已裁决
  2026-08-14「不并入，两套边界成文」——本阶段不消费该裁决（8A 不触屏语法），
  裁决在计划期做出是因为它决定块构造器是否需要服务 screens；结论是不需要，
  构造器只面向 transcript 块。裁决的落地在 8B，D10 的阻塞阶段随之由 8 改
  为 8B。
- 修改文件：
  - 新增：`tests/tui/test_blocks_result.py`（102 行，10 个测试函数 /
    13 items）。
  - 修改：上列 17 个源文件。
  - 删除：`events.py` 的 `_render_branch_segments`（Segment 级手写 `⎿` 分支，
    功能并入 `_branch_row(fill=False)`）。
  - 移动：无。
- 消除的问题条目：
  - S4（装配层部分）：4 种装配写法共 23 处 + events 的 Segment 级第五种（合计 24 个
    调用点），
    折成 `_block`（`branch`/`rule`/`bare` 三形态）与 `_branch_row`；9 处
    省略脚注文案生成折成 `layout/counting.py` 的两个函数（`… N more
    <noun>` 族与 `… N earlier … omitted` 族，含无计数的流式窗口变体）。
    **未消除、去向 8B**：钳制层的三种预算单位、三套措辞、以及窗口硬切与
    `_ClampedOutput` 补 `…` 的行为差异——都是值改变，纯重构段做不了。
  - S5（块内间距部分）：块内的 `Text("")` 空行（13 处）与
    `Padding(…, (0,0,0,2))` 缩进（4 处）不再由各渲染点手写，改由构造器
    统一提供。**未消除、去向 8B**：screens/ 的 27 处屏级
    `console.print()` 空行与 `Padding(…, (0,0,1,N))` 底部空行、以及 slash
    屏不参与惰性协议这一事实。
  - S7：本阶段不处理（D10 已裁决方向，落地在 8B）。
- 建立的不变量：
  - 不变量 3「单一实现」在装配与脚注两处成立：`_block`/`_branch_row` 是
    块装配的唯一构造点，`omitted_more_note`/`omitted_earlier_note` 是省略
    脚注文案的唯一生成点。由 `tests/tui/test_blocks_result.py` 的 10 条用例
    （三形态、`body=None` 退化、未知 form 与 branch 专属参数的 ValueError、
    `indent`、`fill` 的行尾差异、两个文案函数）+ `tests/tui/
    test_events_tool_stream.py` 的
    `test_tool_output_window_branch_is_indented_and_unfilled`（把流式窗口
    「用哪条缩进路线」这条接线钉在集成层）+ 验收 grep（旧四种写法在
    austere/ 内零命中，`branch_ruled(`/`left_ruled(` 的直接调用只剩
    `blocks/result.py`、`layout/rules.py` 定义处、`adapter.py` 审批面板、
    `banner.py` 横幅）守住。grep 部分无自动守卫，登记遗留风险。
  - 四条守卫经红测验证（临时删 `fill=False` 分支 / 删 `rule` 形态的空行 /
    删 events 接线的 `indent=2, fill=False` / 删 branch 专属参数的
    ValueError → 分别 1/1/1/4 failed，恢复 → 全绿）。
- 快照结果：纯重构，**零差异**。`diff -r /tmp/tui-8a-A /tmp/tui-8a-B` 无
  输出，153 场景 / 303 产物逐字节相同（含 approval / tools / replay /
  markdown / screens / transcript / live 全部产物）。红测回滚后重生成 B2
  再次对账，仍零差异。events 输出窗口从 Segment 级手写改走
  `_block(..., fill=False)` + `_PrerenderedLines` 包装这一处风险最高的迁移，
  由 `transcript/streamed-window-generic`、`transcript/streamed-window-live-only`
  与 `live/exec-tool-tail-bash` 等场景的零差异确认逐字节等价。评审轮修复后
  再以 stash 重做 A/B 对账（A2 在暂存前的 `c007d925` 现场、B3 在修复后），
  仍零差异——四项修复全部渲染中性的机器验证。
- 文件规模：最大文件 events.py 1692（既有超阈值文件，本阶段 +2 行，拆分归
  阶段 9D）；其余全部低于阈值（subagent.py 352、tools/base.py 264、
  utility.py 264、diff.py 223、web.py 213、filesystem.py 212、
  execution.py 237、rules.py 161、clamp.py 162、result.py 150、
  counting.py 126、notices.py 119、plan.py 134、interaction.py 73、
  测试 102）。无已拆分文件回长。
- 测试变更：
  - 新增 `tests/tui/test_blocks_result.py`（10 条 / 13 items，含一条
    parametrize 出 4 个 case 的约束用例）：覆盖上列不变量。其中
    `test_branch_row_fill_decides_only_the_trailing_whitespace` 是把「两条
    缩进路线只差行尾空白」这一 8B 待收敛事实钉成机器检查——两条路线中任何
    一条被悄悄改成另一条，它会红。
  - `tests/tui/test_events_tool_stream.py` 增
    `test_tool_output_window_branch_is_indented_and_unfilled`（评审轮 ①）：
    断言窗口分支行首是 `"  ⎿ "`、所有行不以空格结尾。
  - 既有测试断言零改动（纯重构，全部沿用原断言）。
- 验证：`uv run pytest tests/tui` → 730 passed, 3 skipped；`uv run pytest`
  → 2618 passed, 3 skipped（collected 2607→2621：新块测试 13 items + 流式
  窗口接线守卫 1）；`uv run ruff check .` → All checks passed；
  `uv run ruff format --check .` → 584 files already formatted。快照对账
  如上。验收 grep：`Text(""), left_ruled(` / `Padding(branch_ruled(` /
  `Group(head, branch_ruled(` / `_render_branch_segments` 在 austere/ 内
  仅剩 `blocks/result.py` 的 1 处实现与 2 行 docstring 说明；脚注文案字面量
  在 austere/ 内只剩两处描述性注释/docstring，无第二个生成点。
- 边界检查：`git status` 仅 17 个 austere/tui 源文件、2 个测试文件（1 新增、
  1 补守卫）与本台账；core/app 零改动。/tmp 快照产物已删除（含阶段 7 评审轮
  遗留的 7 个旧快照目录），无临时脚本、无调试文件。
- 已处理问题：
  - 计划期实测发现 `Padding` 会把行补白到右边界而 events 手写版不补，两者
    不能压成同一实现——`_branch_row` 因此带 `fill` 参数，两条路线并存并在
    测试中钉住，统一归 8B。这个事实在摸底阶段就写进了计划，未造成返工。
  - 新测试首轮 3 条失败，全是断言写法与真实渲染的细节差、非行为问题：
    `rule`/`bare` 形态的空行行在 margin 包裹下是 `"  "` 而非空串（改断言为
    `_MARGIN`）；`indent` 用例受 Padding 右补白影响（改为 `rstrip` 后比对，
    补白事实由专门的 `fill` 用例承担）。
  - ruff 两轮 I001（新 import 未排序）与一处 E501（counting.py 的模块
    docstring 首行过长），`--fix` + 手工折行处理；随后重生成快照复核仍零
    差异（import 排序与折行渲染中性）。
  - 提交前评审四项发现，逐条实测确认后处置：① minor「流式窗口的缩进/不补白
    在集成层无断言」成立且比描述更彻底——把 `events.py` 接线的
    `indent=2, fill=False` 删成默认值后全套 2613 全绿（`test_events_tool_
    stream.py` 的断言链是子串与行数匹配，行首缩进与行尾空白都不进断言），
    只有快照能抓到（实测差异为分支列从 4 列变 2 列）；构造器层钉住了两条
    路线各自的形态，缺的是「窗口用哪一条」这句接线——新增
    `test_tool_output_window_branch_is_indented_and_unfilled` 以 `pad=False`
    渲染后断言行首 `"  ⎿ "` 与全行无尾随空格。② nit「`_block` 在
    `rule`/`bare` 分支静默丢弃 `indent`/`fill`、`omitted_earlier_note`
    静默忽略 `noun`」成立——前者改为显式 ValueError（与阶段 7 marker 三条
    约束同一口径：静默接受一个不生效的参数会让调用方以为自己控制了缩进），
    并加 parametrize 守卫；后者的无计数支本就没有名词槽位，且两个现有消费点
    都只丢行，直接删掉未被消费的 `noun` 形参而不是加约束（8B 若需要再引入）。
    ③ nit「`form: str` 宜为 Literal」成立，先例比所述更足——`austere/tui/`
    内 `ClipboardKind` 是唯一一处，但全仓 34 处 Literal 是既有约定；新增
    `BlockForm = Literal["branch", "rule", "bare"]`，运行期 ValueError 保留
    （TUI 渲染路径的异常代价高于编辑器报错，两道都要）。④ nit「两个文案
    测试声明了未使用的 `recording_console`」成立（纯函数用例不需要装 console
    单例）——删形参。修复轮后以 stash 重做 A/B 快照对账，仍零差异。
- 偏差：无——按批准计划执行。计划中「若 `render_lines` 的二次渲染带来差异
  就退回自绘」的备选未触发：`_PrerenderedLines` 路线实测逐字节等价。
- 遗留风险：
  - 「装配与脚注各只剩一个构造点」的边界靠验收 grep 兜底，无结构检查守卫；
    若新增渲染点直接手写 `Group(head, Text(""), left_ruled(…))`，测试不会
    红。阶段 12 的 meta-test 是它的归宿。
  - `_branch_row` 的两条缩进路线（`fill=True` 补行尾空白 / `fill=False`
    不补）并存，是 8B 必须二选一的账；在此之前 committed 块与流式输出窗口
    的行尾形态不同，任何依赖行尾空白的比对都要注意这一点。
  - `blocks/result.py` 的 `_result_block` 仍持源行预算、`_capped_code` 仍
    持带行号 Syntax 的独立截断，两者与 `blocks/clamp.py` 的三个视觉行钳制
    体并存——S4 的钳制层在 8B 才合一。
  - 观察登记（未在本阶段范围）：`execution.py` 的命令体
    `Padding(…, (0,0,0,2))` 两处与 subagent 的 URI 行
    `Padding(…, (0,0,0,4))` 两处仍是手写缩进行（非块体，无连接符）；
    `screens/replay.py` 的 `Padding(…, (0,0,1,N))` 8 处把底部空行与左缩进
    混在一个原语里。
- 下一阶段：阶段 8B（块语法值收敛——S4 值段、S5 屏级段、S7，D10 已裁决）。
  开始前需登记并裁决三项新决策：① 钳制预算的统一单位与数字（视觉行为唯一
  单位、各表面的预算值）；② 省略脚注的统一措辞（`… N more line(s)` /
  `… N earlier line(s) omitted` / 无计数变体三者合一的形态）；③ `│` 与
  `⎿` 两种块体形态是否并轨、`⎿` 的 0/2 缩进与 `fill` 二选一。D10 的落地
  （`/messages` 行语法并轨 slash 屏字段语法、两套语法边界写进不变量 7 的
  同族条款）随 8B 一并执行。

### 阶段 8B：块语法值收敛

- 日期：2026-08-14。
- 状态：已完成。
- 类别：外观变更。
- 范围：钳制层合一并统一预算单位与脚注措辞（D18/D19）、`⎿` 缩进与行尾补白
  统一（D20）、屏级空行并入惰性协议（D21）、`/messages` 元数据并轨
  `key=value`（D10 落地）。明确不做（相邻但刻意未碰）：`prompt.py` 的 wizard
  `_clamp_visual_lines`（prompt_toolkit fragment 层，与 rich 渲染栈不同源，
  归阶段 11）；T10 的 `(s)` 括号式复数（9B）；`/tools` 描述行 `Padding` 的
  行尾补白与 `/messages` 的 eviction 行无 kind 标签（登记观察）；D6 的 debug
  视图标记（阶段 10）；`│` 与 `⎿` 的形态并轨（D20 已裁决保留两形态）；
  `print_turn_finished` 的 `trailing_blank`（turn 标记属块级，不在屏级口径
  内）；core/app 一切。
- 执行基线：提交 `e11542e1`，分支 `feat/sub_agent`，工作区干净。涉及源文件
  13 个（`blocks/{__init__,clamp,result}.py`、`layout/counting.py`、
  `display.py`、`events.py`、`adapter.py`、`screens/{banner,listings,notices,
  replay}.py`、`tools/renderers/{execution,subagent}.py`）。快照基线：
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-8b-A` → 153
  场景 / 303 产物。pytest collected：全仓 2621、`tests/tui` 733。
- 依赖决策：D18（预算单位与数字）、D19（脚注措辞）、D20（块体形态与缩进）、
  D21（屏级间距归属）四项新决策与 D10 落地形态，均于 2026-08-14 由用户裁决，
  见决策表。范围本身（8B 不拆、两域一次做完）同日裁决。
- 修改文件：
  - 修改：上列 13 个源文件 + 6 个测试文件 + 1 个快照场景文件
    （`tests/helpers/tui_snapshot/scenarios/screens.py`，随
    `print_user_message` 的 `trailing_blank` 形参消亡）。
  - 删除：`events.py` 的 `_rendered_tool_output_tail`、
    `_RenderedToolOutputTail`、`_tool_output_line_text` 与 8A 引入的
    `_PrerenderedLines`（流式窗口改走共享钳制体后全部失去消费）；
    `_ClampedMarkdown` 泛化为 `_ClampedRenderable` 后原类名消亡；
    `_branch_row`/`_block` 的 `indent`/`fill` 形参与 8A 的「branch 专属参数」
    约束随单一缩进路线消亡；`omitted_earlier_note` 的无计数分支消亡。
  - 新增：无新文件。
- 消除的问题条目：
  - S4：钳制层折成两个渲染体（`_ClampedOutput` 逐行走无界文本并支持
    `extra_omitted`；`_ClampedRenderable` 整体渲染 markdown/Syntax），预算
    单位统一视觉行，脚注措辞两族对称。`_result_block` 的 12 源行、
    `_capped_code` 的 10 源行、流式窗口自绘的 6−2 视觉行三处独立钳制消亡。
  - S5：屏级首尾空行 27 处全部交给 `begin_screen`/`end_screen`，间距机制只剩
    惰性协议一套；空 live region 在欠账时补一行，输入框成为协议里的渲染者。
    协议里的「下一个渲染方」必须是会落盘的那一个：用户回显
    （`print_user_message`）与 REPL 的步间空行（`print_blank`）同批收编，
    前者进出各记一次账，后者由无条件打空行改为结账式 flush（复审修补，见
    「已处理问题」）。
  - S7：D10 裁决保留两套语法（transcript 事件流 / slash 屏查询面板）并把边界
    写进决策表，`/messages` 的第三套行语法并轨 slash 屏字段语法，三→二。
- 建立的不变量：
  - 不变量 3「单一实现」在钳制与间距两处成立：视觉行是唯一预算单位
    （`test_result_block_budget_counts_visual_lines_not_source_lines`、
    `test_tool_output_rendered_box_caps_wrapped_visual_lines`）；脚注只有两族
    且都带计数（`test_omitted_earlier_note_leads_when_reading_from_the_tail`
    以 `TypeError` 钉住无计数变体的消亡）；`⎿` 恒 2 列缩进且不补行尾空白
    （`test_branch_row_indent_is_two_cells_and_leaves_no_trailing_fill` 与
    集成侧的 `test_tool_output_window_branch_is_indented_and_unfilled`）；
    屏级空行只由协议决定（`test_consecutive_screens_are_separated_by_exactly_
    one_blank`、`test_exec_region_supplies_the_owed_blank_when_it_has_nothing_
    else`）。
  - 不变量 7「字形规则按区域一致」的同族条款（两套语法的边界）现由决策表
    D10 的裁决文字承载，无自动守卫，登记遗留风险。
  - 五条守卫经红测验证（临时把钳制改回源行 / `⎿` 缩进改 0 / `end_screen`
    改回打空行 / 空 region 返回 `[]` / `/messages` 去掉 `name=`）→ 13 failed
    （含 8 条既有断言同时红，说明守卫与既有覆盖互相印证），恢复 → 全绿。
- 快照结果：外观变更。116 件产物差异（58 个场景，其余 95 场景零差异），
  逐条对应四项裁决，无账外差异：
  - **D21（屏级间距）31 个场景**：`screens/*`（banner、help、runs、
    runs-empty、stats、stats-overflow、summary、summary-empty、tools-listing、
    user-message-echo、wake-notice 四种）、`approval/*` 的非-tty 面板 9 个、
    `replay/{event-backed-held-block-seal,event-backed-notice-and-plan,
    memory-replay}`、`transcript/{background-task-notified-single,
    compact-node-rules}` —— 全部是首尾空行消失（内容行逐字节不变）。其中
    `replay/memory-replay` 另有一处连带：条目内多段之间的空行（assistant 的
    正文与其 tool calls）随 `Padding(…, (0,0,1,N))` 的底部空行一并消失，
    间距只出现在条目边界。
  - **D20（`⎿` 缩进 + 不补白）28 个场景**：15 个纯缩进右移（web/plan/
    interaction/伴生工具/wake-notice-multi/denied 块等）、10 个缩进 + 行尾
    补白消失（bash/subagent 族）、3 个与 D21 同时出现
    （`approval/bash-approve-merged`、`approval/bash-safety-unavailable-approve`、
    `replay/event-backed-full-turn`）。
  - **D19（脚注措辞）1 个场景**：`transcript/streamed-window-generic` 的
    `… earlier output omitted` → `… 3 earlier line(s) omitted`。
  - **D10 落地 1 个场景**：`screens/messages` 的两行元数据改 `key=value`
    （另含该屏的 D21 首尾空行）。
  - **D18（预算单位）0 个场景**：单位从源行翻为视觉行在现有场景集里不产生
    差异——没有一个场景的正文长到需要折行。据实记录，不虚构差异；该裁决由
    上列两条新守卫覆盖（1000 字符单行不撑开块）。同时记下 D18 的连带口径
    变化：流式窗口的「切了就报省略」改为共享钳制体的「完全没显示才计数、
    部分切除由 `…` 标记」，由
    `test_tool_output_rendered_box_caps_wrapped_visual_lines` 承载（6 行 →
    5 行、无脚注）。
- 文件规模：最大文件 events.py 1624（既有超阈值文件，本阶段 −68 行，拆分归
  阶段 9D）；adapter.py 2103（既有超阈值，+5）；其余全部低于阈值
  （subagent.py 353、tools/base.py 264、utility.py 264、diff.py 223、
  web.py 213、filesystem.py 212、execution.py 237、clamp.py 190、
  result.py 139、rules.py 161、display.py 582、listings.py 183、
  replay.py 234、notices.py 120、counting.py 124）。无已拆分文件回长。
- 测试变更：
  - `test_blocks_result.py`：`fill`/`indent` 参数用例随形参消亡改写为
    「恒 2 缩进 + 不补白」单条；`branch` 形态的期望值加 2 列缩进；
    `_block` 的 branch 专属参数拒绝用例删除（参数已不存在）；
    `omitted_earlier_note()` 的无计数断言改为 `pytest.raises(TypeError)`；
    新增 `_result_block` 的视觉行守卫。
  - `test_events_tool_stream.py`：窗口脚注断言改精确计数；
    `…_caps_wrapped_visual_lines` 的期望从 6 行改 5 行并说明口径变化。
  - `test_renderer_wake_notice.py`：尾部空行断言改为「欠账」断言
    （`owes_transcript_gap()`），多任务行补 `⎿` 缩进断言。
  - `test_prompt_read_prompt.py`：一次性提示回显从 2 行改 1 行（尾部空行交
    协议）。
  - `test_renderer_static_screens.py`：新增连打两屏只得一个空行的守卫与
    `/messages` key=value 守卫。
  - `test_input_app_exec_region.py`：新增空 region 在欠账时补一行的守卫。
  - `tests/helpers/tui_snapshot/scenarios/screens.py`：`user-message-echo`
    场景随 `trailing_blank` 形参消亡去掉该实参。
- 验证：`uv run pytest tests/tui` → 729 passed, 3 skipped；`uv run pytest`
  → 2617 passed, 3 skipped（collected 2621→2620：新增 4 条守卫、删除
  `_block` 的 4 个 parametrize case 与 1 条 fill 用例）；`uv run ruff check .`
  → All checks passed；`uv run ruff format --check .` → 584 files already
  formatted。验收 grep：`_rendered_tool_output_tail` / `_PrerenderedLines` /
  `_ClampedMarkdown` / `fill=` 全仓零命中；`console.print()` 空行在 screens/
  与 events/adapter 内只剩 3 处且都不是屏级首尾（banner 内部 title↔hint 的
  分隔、`print_turn_finished` 的 turn 标记尾行、`_print_tool_renderable` 里
  协议自身的实现）。快照对账如上，B 重生成两次逐字节一致。
  复审修补后重跑：`uv run pytest` → 2606 passed（新增 6 条守卫：回显结账、
  `print_blank` 结账、流式窗口行边界、通知行结账、`_capped_code` 脚注计数、
  `⎿` 量测宽度单一来源）；`uv run ruff check .` 与 `ruff format --check .`
  均通过。外观增量只有一处并已对账：`screens/user-message-echo` 场景的两条
  回显之间现在有一行空行（第二条回显结掉第一条留下的债），正是 D21 要的形状。
- 边界检查：`git status` 仅 13 个 austere/tui 源文件、6 个测试文件、1 个快照
  场景文件与本台账；core/app 零改动。/tmp 快照产物已删除，无临时脚本、无
  调试文件。
- 已处理问题：
  - `_capped_code` 改视觉行钳制后 `tools/tool-write-file` 与
    `approval/write-file-create-approve` 多出一行带行号的空行：Syntax 会把
    内容尾部的换行渲染成第 N+1 行，而 `_ClampedRenderable` 的「丢弃尾部空行」
    判断看的是行内是否有非空白字符——行号列里的数字让那行看起来非空。修法是
    在构造 Syntax 前 `"\n".join(text.splitlines())` 归一化尾换行（原源行截断
    路径顺带做了这件事）。该差异无法对应任何裁决，按缺陷处理。
  - 屏级协议初版把 `begin_screen` 写成「flush 后清账」，导致嵌套屏（replay
    打开一个屏，屏内每个条目再各开一个）的第一个条目读到「已在空行上」而
    紧贴 section rule。改为 flush 后立即记账（屏马上要打内容，从这一刻起
    scrollback 就是 blank-less）。
  - replay 的工具结果条目无条件 `begin_screen`，而安静成功的工具
    （read_file 等 `render_result` 返回 None）什么都不打，于是空行落单成了
    双空行。改为先渲染、有内容才开条目。
  - 复审修补（同阶段内，代码复审发现）：屏级空行债的唯一兑现者是空 live
    region 补的那一行，而它画在 prompt_toolkit 的 app 区域里，
    `patch_stdout(raw=True)` 打印前会擦掉它——债永远进不了 scrollback。于是
    「屏 → 下一条用户回显」丢了分隔空行（banner→首条消息、任何 slash 屏→
    下一条输入，主交互路径每次可见）。修法是让 `print_user_message` 自己进
    协议（进 `begin_screen`、出 `end_screen`），replay 侧原先在外层补的
    `begin_screen` 随之删除；`_exec_region` 的那一行退回它本来的角色——只是
    空闲时的显示，不再被当成结账者。守卫
    `test_user_echo_settles_the_blank_a_screen_left_owing`。
  - 复审修补：`print_blank()` 无条件 `console.print()` 且不更新
    `_transcript_tail`，`app/repl.py` 有二十余处调用。上一条修完后它会与回显
    的 flush 叠成双空行，因此一并收编为
    `flush_transcript_gap(include_text=True)`——已在空行上就不打，打了就清账。
    守卫 `test_print_blank_settles_the_debt_instead_of_stacking_on_it`。
  - 复审修补：流式输出窗口把 ring buffer 拼成一整段文本交给 `_ClampedOutput`，
    后者用 `str.splitlines()` 重新切行——它还在 `\f`/`\v`/`\x85`/U+2028 处断行，
    而流侧只按 `\n` 归一化。实测 `one\ntwo\fthree\n…`：`two` 整段被挤出尾部
    窗口，脚注也从 ring buffer 口径的 1 行报成 2 行。修法是
    `_tool_output_window_text` 改名 `_tool_output_window_lines` 直接交行，
    `_ClampedOutput` 接受 `str | Sequence[str]`。守卫
    `test_tool_output_window_keeps_the_streams_own_line_boundaries`。
  - 复审修补（文档漂移）：`print_wake_notice` 的 docstring 仍写「Always ends
    on a blank line」而实际走 `end_screen`；`BranchRuled` 的 docstring 仍在
    描述已随 D20 消亡的两条缩进路线。均按现行行为改写。
  - 复审修补（第二轮）：`print_info`/`print_error` 同样是协议外的直接打印却
    不记账，而 `print_banner` 的无条件首部空行已换成按欠账补的
    `begin_screen()`——启动时 tail 为空，于是 `cli.py:283/334/388` 的三条
    警告行与 banner 之间的空行消失（`events.py:745/798` 两处兜底 info 同源，
    症状是其后若跟屏/回显不再分隔）。两个函数末尾统一 `note_transcript_text()`
    （只记尾账、不加前导 flush——连续 info 行本就该紧排）。守卫
    `test_notice_line_books_the_blank_for_the_screen_below_it`。
  - 复审修补（第二轮）：`_capped_code` 改成整体 Syntax 后，10 行预览的代价
    随文件规模走——实测 200/1000/5000 行分别 17.5/55/209 ms，而先切再高亮
    只要 0.5 ms。输入是自动批准写入的 `arguments["content"]`（模型整份文件，
    受输出上限约束但正是 docstring 里「one LLM message」那一档）。改为只高亮
    `cap * _SYNTAX_PREFIX_HEADROOM`(=4) 行的前缀，被切掉的源行经
    `_ClampedRenderable.extra_omitted`（与 `_ClampedOutput` 同名同义）继续计入
    脚注：5000 行仍报 `… 4990 more line(s)`，耗时回到 1.6 ms。唯一可见差异是
    行号槽宽度按前缀而非全文取值（5000 行文件由 4 位收回 2 位，与 8B 之前的
    源行截断路径一致）；已登记的快照场景内容均在 40 行以内，前缀即全文，零
    差异。守卫 `test_capped_code_footer_counts_the_whole_file_not_the_prefix`。
  - 复审修补（第二轮）：`_tool_output_body_options` 把 `⎿` 正文宽度算式
    （`max_width - 4`）抄了第二份，与 `BranchRuled` 的 `prefix_width` 加
    `_BRANCH_INDENT` 同值不同源——头行的 `latest N lines` 用前者量、脚注用
    后者实渲，D20 的缩进一改就会静默错位。收敛为
    `layout/rules.branch_body_options`（`BranchRuled` 自己也用它）加
    `blocks/result._branch_body_options`（绑定 `_BRANCH_INDENT`），events 侧
    的第二份删除。守卫
    `test_branch_body_options_measure_at_the_width_the_branch_renders_at`。
  - 三条新守卫均经红测：改坏源后分别报「无分隔空行」「`… 30 more` 而非
    `… 490 more`」「量测宽 58 ≠ 实渲 56」，还原后全绿。
- 偏差：与批准计划的差异一处——计划写「`_result_block` 无 lang 时用
  `_ClampedOutput`、有 lang 时用 `_ClampedRenderable`」，实施如计划；但计划
  未预见 `_capped_code` 的尾换行问题与屏级协议的两处记账细节，三者都在
  「差异逐条对账」步骤中暴露并修正，未产生计划外的外观改动。
- 遗留风险：
  - D18 的单位统一在现有快照场景里无差异见证，只有两条守卫覆盖；若将来
    有人把某处预算改回源行，快照不会红，只有守卫会。
  - 两套语法的边界（transcript 块语法 vs slash 屏面板语法）只有决策表的文字
    与本记录，无结构检查；新增屏若照抄 transcript 的 `●`/`⎿` 不会被拦下。
  - 屏级协议依赖每个屏正确成对调用 `begin_screen`/`end_screen`，且「有内容
    才开屏」的判断在调用方（replay 的工具结果条目就是这样修的）；新增屏
    漏调或错调只在快照里现形。
  - 观察登记（未在本阶段范围）：`/tools` 描述行的 `Padding` 仍补行尾空白
    （屏内缩进，非 `⎿` 分支，D20 未覆盖）；`/messages` 的 eviction 行没有
    kind 标签，与其余行的 `[i] <kind>` 形状不齐；wizard 的
    `_clamp_visual_lines` 仍是独立的第三份钳制（跨渲染栈，归阶段 11）。
  - 观察登记（复审第二轮，裁定不动）：`_result_block` 的「正文全空」判定口径
    从「前 limit 行全空」放宽成「全文全空」，于是「前 12 行空、内容在更后面」
    的结果由整块被吞变成渲染 12 行空分支加一条 `… N more`。两种都不理想，新
    行为不算更差，登记为已变的边角。
  - 观察登记（复审第二轮，裁定不动）：`display.py` 现有三个方法写同一个状态
    转移（`note_transcript_text` / `begin_screen` / `end_screen`，后者只是
    命名不同的同一次记账）。语义命名有价值，但协议此刻靠命名而非类型约束；
    若再加第四个，应在阶段 9 的私有名提升里一并收敛成显式的状态类型。
- 下一阶段：阶段 9（事件流状态对象化、破环、私有名提升——S1–S3，纯重构）。
  开始前需确认 `events.py` 的 8 个模块级可变全局清单是否随 8A/8B 的改动发生
  变化（本阶段删除了 `_rendered_tool_output_tail` 等函数，但未触碰全局），
  以及 `blocks/` 与 `layout/` 新增的下划线私有名（`_block`、`_branch_row`、
  `_ClampedRenderable`）在私有名提升时的落点。

### 阶段 9：事件流状态对象化、破环、私有名提升

- 日期：2026-08-14。
- 状态：已完成。
- 类别：纯重构。
- 范围：S3 事件流 8 个模块级可变全局收进 `EventStreamState`；S1 事件回放驱动
  上移至新建的 `austere/tui/replay.py`，`events` ↔ `screens` 的 4 处函数内
  import 清零；S2 全量私有名提升（19 个跨模块符号 + 三处包门面私有段清空）；
  台账指派给本阶段的两个顺路项——D8 轮换实现统一到 `layout/text.rotate_word`、
  阶段 2 遗留的 `(stream, line)` 死元组清理；新增结构 meta-test
  `tests/tui/test_tui_structure.py`。明确不做（相邻但刻意未碰）：`events.py`
  与 `adapter.py` 的物理拆包（9D）；`prompt.py`/`input_app.py` 进 `controls/`
  （9D）；T10 复数写法与 `_READ_ONLY_TALLY_TENSE` 时态表的搬迁（9B）；文案
  外置（9C）；仅测试消费的内部符号（`adapter._tool_tail_rows`、
  `display._TOOL_TAIL_LINES`、`events._HANDLERS` 等）保持私有——不变量 5 管的
  是生产代码的跨模块契约，把测试用的内部量一并公开等于把实现细节钉成 API；
  `display.py` 三个记账方法收敛成显式状态类型（8B 登记的条件是「若再加第四
  个」，本阶段没有第四个）；core/app 一切。
- 执行基线：提交 `b57ee6c1`，分支 `feat/sub_agent`，开始时工作区干净。涉及
  源文件 25 个（`events.py` 1621、`adapter.py` 2103、`display.py` 582、
  `screens/replay.py` 240、`layout/text.py` 54、`blocks/` 4 个、`tools/` 11 个、
  三处包门面）+ 新增 `replay.py`。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-9-A` → 153 场景 /
  303 产物。pytest collected：全仓 2626、`tests/tui` 738。
- 依赖决策：D8（2026-08-14 已裁决保留轮换，两份实现的统一归本阶段）。本阶段
  的四项范围裁决于计划期（2026-08-14）由用户作出：S2 取全量；S1 破环落点取
  「新建 `austere/tui/replay.py`」（另两个选项为「驱动并入 events.py」与
  「notices 下移」）；两个顺路项都做；一个 commit。无未裁决项。
- 修改文件：
  - 新增：`austere/tui/replay.py` 73；`tests/tui/test_tui_structure.py` 172。
  - 修改：25 个源文件 + 24 个测试/设施文件（清单见 git 记录）+
    `doc/v2_current_structure.md`（结构树补 `replay.py`、改名后的
    `build_select_app`、screens 与 events 的职责描述；复审修补，见「已处理
    问题」）。历史台账类文档按 2B 的先例保持原文——`test_suite_migration.md`
    第 599 行仍写 `_build_select_app`，那是它记录当时事实的原句。
  - 删除：`events.py` 的 `_reset_read_only_batch` / `_reset_tool_output_windows`
    / `_reset_suppressed_write_result_details`（三个单调用点的清空函数并入
    `EventStreamState.reset_turn`）；`display._choose_stream_status_word`
    （随 D8 折入 `rotate_word`）；`screens/replay.py` 的 `print_run_replay` /
    `_print_event_replay`（移入 `tui/replay.py`）。
  - 移动：事件回放驱动 `screens/replay.py` → `austere/tui/replay.py`。未移动
    任何测试文件，故无 node ID 守恒记录之需。
- 消除的问题条目：
  - S1：`events.py` 的 3 处 `from austere.tui.screens import …` 与
    `screens/replay.py` 的 1 处 `from austere.tui.events import …`（另有一处对
    已在模块级导入的 `get_display` 的冗余重复导入）全部消失。依赖恢复单向：
    `replay → events → screens`。破环后该环由 Python 自身兜底——实测把边加
    回去（`from austere.tui.events import on_event_v2` 写进 `screens/replay.py`
    模块级）直接在 collection 期 `ImportError: partially initialized module`。
  - S2：19 个跨模块私有名提升（`blocks/` 10：`block`/`result_block`/
    `branch_row`/`branch_row_body_options`/`capped_code`/`ClampedCommand`/
    `ClampedOutput`/`ClampedRenderable`/`render_review_diff`/`guess_lang`；
    `tools/base` 5：`tool_head`/`strip_exit_code`/`safe_error_block`/
    `is_error_result`/`preview_value`；`execution` 1：
    `BackgroundTaskCompanionRenderer`；`events` 1：`print_tool_renderable`；
    `prompt` 2：`build_select_app`/`build_question_wizard_app`）。
    `_branch_body_options` 改名带前缀是为避免与 `layout.branch_body_options`
    同名不同义（前者绑定 `_BRANCH_INDENT`，后者收 indent 形参）。三处包门面
    （`blocks`/`tools`/`screens`）与 `layout` 门面的私有再导出段清空，7 个
    仅测试消费的符号改由测试从属主模块直接 import。AST 复核：生产侧跨包私有
    import 归零。
  - S3：8 个模块级可变全局收进 `EventStreamState`，7 处 `global` 语句清零；
    模块级只剩 `_STATE` 持有者与常量表。`adapter.py` docstring 里「per-session
    状态迁移」的过时声明（S3 指出它只覆盖了 adapter 自身）按现状改写。
  - T9 余项（阶段 2 遗留风险指派）：`(stream, line)` 元组的 stream 半边从
    `_ToolOutputWindow.lines`、`_append_tool_output_line` 形参、
    `_tool_output_tail_lines` 返回值、`display.ToolTail.lines`、
    `show_tool_output_lines` 形参一路清到 `adapter._tool_tail_rows` 的
    `(_stream, line)` 解包。`pending_stream` 保留——它决定分片续接还是断行，
    删了会改行为，字段注释写明这条分工。
  - D8 落地：`events._choose_done_word` 与 `display._choose_stream_status_word`
    两份「避开上一次的词」折成 `layout/text.rotate_word`；词表与「上一次是
    什么」的记忆仍归各自消费方（规则共享、记忆不共享）。
- 建立的不变量：
  - 不变量 4「依赖单向无环」：由 `test_no_function_level_tui_imports` 与
    `test_module_level_import_graph_is_acyclic` 守（后者同时收
    `from x import y` 与 `import x` 两种语句——后者才是 Python 自己容得下的
    环形式）。
  - 不变量 5「无跨模块私有名导入」：由
    `test_no_cross_package_private_name_imports` 守（同包内私有互读放行，
    跨包必须公开）。
  - 不变量 6「状态归属对象」：由 `test_event_stream_state_lives_on_the_state_object`
    守（events.py 模块级可变量白名单 `["_STATE", "_HANDLERS"]`）。
  - 不变量 3「单一实现」在轮换与截断标记两处延伸：`rotate_word` 是唯一实现，
    无自动守卫，靠 `layout` 门面唯一导出点 + 评审。
  - 五条断言全部经红测：① 在 `screens/replay.py` 加函数内 import →
    `function-level austere.tui imports`；② 加 `import austere.tui.events` →
    `import cycles: events -> screens -> screens.replay -> events`；③ events 加
    跨包私有 import → `cross-package private imports`；④ events 加
    `_stray_batch` → `unexpected module-level mutable state`；⑤ `reset_turn`
    加 `last_done_word = None` → 轮换记忆断言红。逐条还原后全绿。复审修补后
    补做三条：同包兄弟私有导入（`renderers/subagent` → `renderers/execution`
    的私有常量）确认放行；门面再导出私有名 + 外部消费确认在**消费方**一侧
    报红；`_stray: dict = dict()` 确认被新的工厂调用判据抓住。
- 快照结果：纯重构，**零差异**。153 场景 / 303 产物，`diff -r /tmp/tui-9-A
  /tmp/tui-9-B` 无输出；再生成一次 `/tmp/tui-9-B2` 与 B 逐字节一致（进程间
  稳定）。阶段内另做了三次中途对账（S3+D8 后、S1 后、死元组清理后），均零
  差异，因此任何一步引入的差异都能定位到那一步。
- 文件规模：新增文件最大 `tests/tui/test_tui_structure.py` 190、
  `austere/tui/replay.py` 73，均远低于阈值。既有超阈值文件两个：`events.py`
  1621 → 1647（+26：状态类 47 行、删掉三个清空函数与散落的全局声明 −21），
  `adapter.py` 2103 → 2106（+3：docstring 改写 +4、`(_stream, line)` 解包 −1）。
  两者的拆分归 9D（`events.py` → `stream/`、`adapter.py` 渲染职责 → `live/`），
  本阶段是那次拆分的前置条件而非它本身。无已拆分文件回长。
- 测试变更（本阶段无外观变更，测试改动全部是符号/路径跟随，唯一的行为性新增
  是结构守卫）：
  - 新增 `tests/tui/test_tui_structure.py` 5 项，覆盖不变量 4/5/6 与
    `last_done_word` 不进 reset 的约束（复审修补后其中「同包放行」按目录
    判定、状态归属按工厂调用识别并排序比较，改状态的那条走 fixture 归还）。
  - `test_display.py`：`_choose_stream_status_word` 随实现消亡，两条测试改为
    经 `DisplayManager` 的公开路径驱动（`_stream_status_label`），patch 目标
    从 `austere.tui.display.random.choice` 改为 `austere.tui.layout.text.random.choice`；
    `ToolTail` 用例的 `("stdout", x)` 元组改纯行。
  - `test_layout_text.py`：新增 `rotate_word` 的两条守卫（剔除 current、
    单词表回落）。
  - `test_events_tool_stream.py` / `test_events_tool_blocks.py`：窗口断言改走
    `get_event_stream_state().tool_output_windows`；`window.lines` 断言从元组
    改纯行。
  - `test_events_background_blocks.py` / `test_task_panel.py` /
    `test_input_app_exec_region.py`：`ToolTail` 构造与 `tail.lines[-1][1]`
    索引随元组消亡改写。
  - 9 个测试文件随改名更新符号；6 个测试/设施文件更新 import 路径
    （`print_run_replay` → `austere.tui.replay`；`_replay_tool_status_line`、
    `_wake_style`、`_wake_status_text`、`_REGISTRY`、
    `_EXPLORE_RESULT_PREVIEW_LINES`、`_TOOL_DISPLAY_NAMES`、
    `_READ_ONLY_TALLY_TENSE` 改从属主模块取）。
  - `tests/helpers/tui_snapshot/harness.py`：两处 `random` patch
    （`tui_events` / `tui_display`）合并为一处（`layout.text`）；
    `_last_done_word` 的清零改走状态对象；钉扎清单第 2 条按现状改写。
- 验证：`uv run pytest tests/tui` → 742 passed, 3 skipped；`uv run pytest` →
  2630 passed, 3 skipped（collected 2626 → 2633：新增 5 条结构守卫 + 2 条
  `rotate_word` 守卫）；`uv run ruff check .` → All checks passed；
  `uv run ruff format --check .` → 586 files already formatted。快照对账见
  「快照结果」。
- 边界检查：`git status` 仅 `austere/tui/` 25 个源文件 + 1 个新增源文件、
  24 个测试/设施文件 + 1 个新增测试文件与两份文档（本台账、
  `v2_current_structure.md`）；`austere/core`、`austere/app`、`austere/api`
  零改动（grep 确认）。/tmp 下的快照产物已删除，仓库内无产物、无临时脚本、
  无调试文件。复审修补后全部重跑一遍，数字与上面一致（2630 passed /
  3 skipped、快照 `diff -r` 零差异、ruff 两项通过）。
- 已处理问题：
  - `test_module_level_import_graph_is_acyclic` 的第一次红测没红：把
    `from austere.tui.events import on_event_v2` 加回 `screens/replay.py` 时，
    Python 在 collection 期就以 `ImportError`（partially initialized module）
    先失败了，断言根本没跑到。这暴露了守卫的一个真缺口——它当时只收
    `ImportFrom`，而那正是 Python 自己拒绝的形式；真正能悄悄成环的是
    `import austere.tui.events` 这种「调用期才解名」的写法，守卫看不见。
    修法是让静态收集同时认 `ast.Import`，改后红测得到预期的
    `import cycles: … -> …` 断言失败。
  - `_last_done_word` 是本阶段最接近踩雷的一处：它今天不被
    `reset_event_stream_v2` 清（快照 harness 靠手动置 `None` 钉扎），若顺手
    写进 `reset_turn()`，同一场景里两个 turn 标记会选到同一个词、快照必红。
    计划期即识别并写进字段注释，另加一条守卫钉住。
  - 改名扫描一次覆盖 austere + tests 全仓（含注释与 docstring 里的符号引用），
    随后 `ruff check --fix` 整理了 6 处 import 顺序。`_block` → `block` 的
    正则用负向边界避开了 `_result_block`/`_capped_code`，事后 AST 复核确认无
    误伤；`block` 作为公开名与 `display.py` 里的同名局部变量不冲突（该文件
    不导入 blocks）。
  - 复审修补（提交前，用户代码复审）四条，均先复现再修：
    - 结构守卫的「同包放行」判据与它自己的声明相反。放行条件写的是
      `target == owner or target.startswith(module + ".")`，而 owner 取的是
      点名父级——`renderers/subagent.py` 读 `renderers/execution.py` 的私有名
      时 owner ≠ target，会被判为违规，与守卫 docstring 的「包内（同一目录）
      互读私有名是内部实现细节」以及本记录登记的遗留风险直接矛盾。今天全仓
      没有这种导入，所以测试是绿的——这类「声称不拦、实际会拦」的守卫会在
      9D 之后第一次合法的同包导入上炸，且台账里那条残余风险实际不成立。
      根因是判据按**点名**比而不是按**目录**比：`austere.tui.events` 与
      `austere.tui.screens` 的点名父级都是 `austere.tui`，但一个是
      `tui/events.py`、一个是 `tui/screens/__init__.py`，中间隔着包边界。
      改为按源文件所在目录比较（`_modules()` 随之带上路径）。副产品是判据
      变得更准：门面把子模块私有名再导出这件事本身现在放行，但**消费方**
      那一侧仍然报红——边界该在的地方还在。
    - 状态归属守卫可绕过且依赖源码顺序：只认 list/dict/set 字面量，
      `_x: dict = dict()` 看不见；断言 `mutable == ["_STATE", "_HANDLERS"]`
      在两个模块级赋值调换顺序时就红。改为识别 list/dict/set/defaultdict/
      deque/Counter/EventStreamState 的工厂调用（外加推导式），断言改排序
      比较——这条不变量管的是「有哪些」，不是「先写哪个」。
    - 新增结构测试直接改进程级单例且没有 try/finally：`last_done_word` 按
      设计不被 `reset_event_stream_v2` 清除（conftest 的 autouse 复位走的
      正是它），所以断言一旦失败，手写的收尾行不执行，值会跨测试泄漏，与
      AGENTS.md 的「no shared mutable state across tests」相抵。改为
      `scratch_stream_state` fixture 在 finally 里原样放回；同处塞进
      `list[_ReadOnlyToolCall]` 的 `object()` 哨兵换成真实条目。
    - 改名扫描漏了 `doc/`：`v2_current_structure.md` 仍写 `_build_select_app`、
      仍把 run replay 记在 `screens/`，结构树里也没有新增的 `replay.py`。
      三处按现状改写。历史台账类文档（`test_suite_migration.md`）按 2B 的
      先例保持原文。
- 偏差：与批准计划有两处出入。① 计划写「新增结构 meta-test 三条断言」，实际
  五条——`rotate_word` 的两条守卫落在 `test_layout_text.py`，结构文件里则多出
  `last_done_word` 不进 reset 这一条（它是本阶段最容易被后人「修好」的约束，
  只靠注释不够）。② 计划的结构守卫只收 `from x import y`，实施中经红测发现
  必须同时收 `import x`（见「已处理问题」），范围相应扩大。两处都不改变阶段
  类别与验收结论。
- 遗留风险：
  - 层级表与实际依赖仍有一处不符（**登记观察，本阶段不动代码**）：
    `screens/*`、`blocks/`、`tools/` 都 import `display`，而层级表把 `display`
    记在 ④、`screens` 记在 ③，方向与实际相反。实情是 `display` 与 `console`
    是全层可用的单例服务（`adapter.py` docstring 已如此声明），不是第 ④ 层的
    普通成员。建议阶段 12 文档收尾时按「服务层」修订层级表，而不是为了迁就
    表格去搬 `display`。
  - `austere/tui/replay.py` 是层级表之外新增的一行（已在目标结构里登记为 9D
    时并入 `stream/replay.py`）。在并入之前，「回放」这一个关注点分布在两个
    文件：驱动在 `tui/replay.py`，条目块打印器在 `screens/replay.py`。这是
    破环的代价，不是理想终局。
  - 结构守卫只覆盖 `austere/tui/`。跨包私有名的判据是「同一目录放行」（复审
    修补后按源文件目录比较，与守卫自己的声明一致），因此 `tools/renderers/*`
    之间互读私有名（如 `subagent` 继承 execution 的基类，本阶段已公开化）
    不会被拦；同包内新加的私有依赖仍只靠评审。
  - 仅测试消费的内部符号（`adapter._tool_tail_rows` 等 20 余个）保持私有并从
    属主模块直接 import。好处是不把实现细节钉成 API，代价是 9D 搬动
    `adapter.py`/`events.py` 时这些 import 路径会集中失效——届时是机械修复，
    但数量不小（`_tool_tail_rows` 一个就有 13 处）。
  - `EventStreamState` 现在是一个进程级单例（`_STATE`）。它满足「状态归属
    对象」，但仍不是 per-session：真要跑两个并发会话，`get_event_stream_state()`
    得先有会话上下文。本次不引入，因为 `console`/`display` 同样是单例，单独
    改一个不解决问题。
- 下一阶段：按台账顺序是阶段 9B（计数与时态格式化器统一，外观变更，依赖
  D14 未裁决——开始前必须先裁决 ICU 风格完整规则还是「单复数两栏 + 计数
  格式化器」）。9B 的找齐清单在阶段 2B 记录里（T10 九处 `(s)` 复数散在五个
  文件），另需把 `layout/counting.py` 的 `_READ_ONLY_TALLY_TENSE` 与
  `blocks/` 的省略脚注 `(s)` 一并纳入。若先做 9D（物理分解），则本阶段建立的
  `EventStreamState` 与 `tui/replay.py` 是它的两个直接输入。

### 阶段 9B：计数与时态格式化器统一（T10、T11、D14）

- 日期：2026-08-14。
- 状态：已完成。
- 类别：外观变更。
- 范围：新建 `austere/tui/messages/`（层 ①，与 `theme.py` 平级）承载词形数据
  ——名词的 CLDR 复数形式表、动作的时态词对表、各 locale 自己的
  `plural_category`；`layout/counting.py` 新增全 TUI 唯一的计数短语生成点
  `count_phrase`，5 套复数写法（括号式 `(s)`/`(es)`、条件 `-s`、内联
  `{'s' if}`、if/else 双串、恒复数）全部收口到它；`_READ_ONLY_TALLY_TENSE`
  移出原语层，`Ran`/`Running` 前缀分支收编为 `run` 这一条词对，原语层只留
  「展示标签 → (动作, 名词)」的路由表；补齐 12 个快照场景把此前无对照的计数
  分支钉进基线。明确不做（相邻但刻意未碰）：用户可见文案外置（9C——本阶段只
  建了 `messages/` 的词形段，整句条目一条未迁）；locale 的**来源**（D12 未
  裁决，`resolve_locale(None)` 恒返回默认，不读环境变量、不读
  `setting.json`）；第二种语言的实际翻译；`key=value` 与带单位符号的读数
  （`87s`、`1234ms`、`n=5`、`timeout=30s`、`{days}d`、`keys=3`、
  `/stats` 的字段行）——它们不是计数短语，判据写进 `count_phrase` docstring；
  T5 大小写约定（未被任何阶段认领，见 T5 行注）；物理拆包（9D）；core/app 一切。
- 执行基线：提交 `82995ea5`，分支 `feat/sub_agent`，开始时工作区干净。涉及
  源文件 14 个（`adapter.py` 2106、`events.py` 1647、`layout/counting.py` 124、
  `layout/__init__.py`、`blocks/diff.py`、`blocks/result.py`、`input_app.py`、
  `screens/listings.py`、`screens/notices.py`、`tools/base.py`、
  `tools/renderers/` 四个）+ 新增 `messages/` 2 个。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-9b-A` → 165 场景 /
  327 产物；基线在「只加了本阶段的快照场景、`git status austere/` 为空」的
  工作区上生成，即产品源码与 `82995ea5` 逐字节一致（新增场景是设施改动，先
  入基线才能让它们的差异也进入对账）。pytest collected：全仓 2633、
  `tests/tui` 745。
- 依赖决策：D14（本阶段计划期 2026-08-14 裁决，见决策表）。同期由用户作出的
  另三项范围裁决：收口范围取**全量**（含台账原盘点未列的恒复数一族）；词形
  数据落点取「9B 就建 `messages/`」，因而 D11 被部分预定为「模块内常量表」
  （已在决策表 D11 行登记）；9C 与 9D 顺序对调（原因记录见总体阶段表后）。
  无未裁决项。
- 修改文件：
  - 新增：`austere/tui/messages/__init__.py` 88、`austere/tui/messages/en.py`
    62；`tests/tui/test_layout_counting.py` 165。
  - 修改：14 个源文件 + 12 个测试/设施文件 + `doc/v2_current_structure.md`
    （结构树补 `messages/`，`layout/` 一行补注 counting 的职责）。
  - 删除：`layout/counting.read_only_tally_noun`（返回带前导空格的名词串，是
    条件 `-s` 那一套的载体）与 `_READ_ONLY_TALLY_NOUNS` / `_READ_ONLY_TALLY_TENSE`
    两张表（合并为一张路由表 `_READ_ONLY_TALLY` + 目录里的词形）。
  - 移动：时态词对 `layout/counting.py` → `messages/en.TENSES`。未移动任何
    测试文件，故无 node ID 守恒记录之需。
- 消除的问题条目：
  - T10：5 套复数写法归一。① 括号式 5 处（`ClampedOutput` 的两族脚注、
    review diff、`regex_match`、`web_search`）；② 条件 `-s` 3 处
    （read-only tally 名词、`_background_clause`、状态栏 chip）；③ 内联
    `{'s'/'es' if}` 2 处（`web_search` 结果数、`regex_match` 命中数）；
    ④ if/else 双串 1 处（`update_file` 的 `N occurrences`/`1 occurrence`）；
    ⑤ 恒复数 17 处（`_tool_count_segments`、子代理成本条的 steps/tools/tokens、
    `explore` 折叠头、`/messages` 标题、wake notice 多任务头、`text_count`
    的 chars/words/lines、`date_math` 的 days、`hash_text` 的 bytes、
    `json_parse`/`regex_match`/`web_fetch` 的 chars、`web_search` 的
    max_results、`tools/base` 的预览 `<N chars>`、流式窗口头的
    `latest N lines`、剪贴板图片大小的 bytes）。
  - T11：时态词对入 `messages/en.TENSES`，键由展示标签改为**动作**——`Read`
    与 `FileInfo` 是两个工具两个动作，`git_log`/`git_diff` 是两个工具同一个
    动作，原表把这三件事压在一个维度里，所以 `Ran`/`Running` 只能作为代码
    分支存在。改后它就是 `run` 这一条普通词对。
  - 阶段 1 挂账的 `1 tools` 复数错（当时的原话是「现状如实入快照」）随
    `_tool_count_segments` 走格式化器消失。
- 建立的不变量：
  - 不变量 11「形态不硬编码」由三条 AST 守卫守（`tests/tui/test_tui_structure.py`，
    阶段 9 建立该文件时即写明由后续阶段扩展）：
    ① `test_count_phrase_nouns_are_all_in_the_catalog`——所有传给
    `count_phrase`/`omitted_more_note` 的字面量名词键必须在 `en.PLURALS` 里
    （目录缺键时 `_plural_form` 原样返回 key，渲染不崩但那一处就永远单形态，
    静态收齐是唯一能当场报红的办法）；② `test_no_bracketed_plural_forms`
    ——渲染路径的字符串常量（含 docstring）不得再出现 `(s)`/`(es)`；
    ③ `test_no_bare_counted_nouns_outside_the_formatter`——f-string 里不得
    出现「插值 + 空格 + 词形表中的名词」。判据只认词形表里的词，所以
    `n={max_count}`、`{ms}ms`、`+{n} more` 这类 key=value 与单位读数不会误伤
    （现存 f-string 已逐个核对，零误报）。
  - 三条均经红测：在 `tools/renderers/git.py` 分别造出未登记键
    `count_phrase(max_count, "commit")` → `count nouns missing from
    messages.en.PLURALS`；`f"{extra} body line(s)"` → `bracketed plural
    forms`；`f"{max_count} commands"` → `hand-written count phrases`。逐条
    还原后全绿。
  - 不变量 3「单一实现」在计数短语上延伸：`count_phrase` 是唯一生成点，由守卫
    ③ 兜住；`_plural_form` 保持私有，不给第二个入口。
  - i18n 接口的**缺 key 回退**首次被真正执行：`test_layout_counting.py` 注入
    一份只覆盖 `file` 且把 2 也算 `one` 的伪 locale，断言词形回退默认 locale
    而**类别仍由伪 locale 的规则选**。这直接兑现阶段 0 登记的「避免接口在只有
    一份目录的条件下被设计成事实上的常量表」。
- 快照结果：外观变更，差异逐条对应决策。比对 165（A）/166（B）场景，
  `diff -r /tmp/tui-9b-A /tmp/tui-9b-B` 命中 45 个文件（22 个场景 × .txt/.ansi
  + manifest），差异行去重后共 32 条，全部落在下面三组之内，无第四类：
  - **A 组｜括号式消亡（每个 count 都变）→ D14 + T10**，5 条句式：
    `… N more line(s)` → `… N more lines` / `… 1 more line`；
    `… N earlier line(s) omitted` → `… N earlier lines omitted` /
    `… 1 earlier line omitted`；`… N more diff line(s)` → `… 10 more diff
    lines` / `… 1 more diff line`；`… N more match(es)` → `… 1 more match`；
    `… N more result(s)` → `… 1 more result` / `… 2 more results`。
  - **B 组｜恒复数在 n=1 时变 → D14 + T10**，12 条：`1 tools`→`1 tool`
    （live `N tools` 段与子代理成本条各一）、`1 steps`→`1 step`、
    `1 tokens`→`1 token`、`history · 1 items`→`1 item`、
    `1 chars`→`1 char`（TextCount 调用行/结果行、WebFetch 调用行/结果行）、
    `1 words`→`1 word`、`1 lines`→`1 line`（含既有 `tool-text-count` 场景里
    n=1 的 lines 位）、`= 1 days`→`= 1 day`、`1 bytes`→`1 byte`、
    `1 results`→`1 result`。
  - **C 组｜输出不变、仅实现并轨（零差异，点名备查）**：read-only tally 的
    名词与时态（`counting-tense-matrix` 逐字节不变）、`_background_clause`
    （`background-clause` 不变）、状态栏 chip（`chip-and-tool-counts` 只有
    `tool-count n=1` 一行变，chip 四行不变）、`update_file` 的
    `N occurrences`/`1 occurrence`、`web_search`/`regex_match` 的内联条件
    复数、`explore` 折叠头与多任务 wake notice（恒 ≥2）、流式窗口头的
    `latest 8 lines`、剪贴板图片大小的 bytes。
  - 另有 `sheets/plural-forms-matrix` 为 B 独有（`Only in B`），是本阶段新增
    的词形全矩阵，基线无对照物，不属差异。
  - 差异条目数 ↔ 决策条目数的对应关系：17 条差异句式 → 1 项决策（D14）+
    1 个问题条目（T10），多对一。T11 的搬迁零可见差异。
  - 进程间稳定性：重新生成 `/tmp/tui-9b-B2` 与 B 逐字节一致。
- 文件规模：新增文件最大 `tests/tui/test_layout_counting.py` 165、
  `austere/tui/messages/__init__.py` 88、`en.py` 62，均远低于阈值。
  `layout/counting.py` 124 → 169（+45：`count_phrase`/`_as_count`/`_plural_form`
  三个函数与它们的注释，减去两张表合一省下的行）。
  `tests/tui/test_tui_structure.py` 190 → 281。既有超阈值文件两个未变：
  `events.py` 1647（±0）、`adapter.py` 2106 → 2107（+1，流式窗口头拆成两行）；
  两者的拆分归 9D。无已拆分文件回长。
- 测试变更：
  - 因外观有意变更而更新：7 个测试文件里 `more line(s)` → `more lines`、
    `earlier line(s) omitted` → `earlier lines omitted` 的断言
    （`test_events_tool_stream` / `test_events_tool_blocks` /
    `test_events_result_suppression` / `test_tool_renderers_bash_result` /
    `test_tool_renderers_registry` / `test_tool_renderers_write_file` /
    `test_tool_renderers_explore`），其中 `test_events_tool_stream` 的
    n=1 那条改为断言真单数 `… 1 earlier line omitted`——那正是本阶段要证明
    的分支。`test_blocks_result.py` 的两条脚注断言扩为覆盖单/复数与
    `diff line`/`match` 两个名词键。
  - 新增 `tests/tui/test_layout_counting.py` 14 项：类别选择、`grouped`
    千位分隔、无名词、未知键原样返回、JSON 数字字符串归一、脚注两族、
    tally 路由，两张源表的词条穷尽断言（补守卫覆盖不到的变量 noun 实参，
    见「已处理问题」复审第 1 条），以及 locale 解析、伪 locale 回退与
    「只翻了一半」的 locale 不崩。
  - 新增 3 条结构守卫（见「建立的不变量」）。
  - 快照设施：新增 12 个场景（`tools` 10、`screens` 1、`sheets` 1）进基线 A，
    改动后再加 `sheets/plural-forms-matrix` 1 个；`sheets/counting-tense-matrix`
    与 `chip-and-tool-counts` 的源码随 API 改写为调用生产路径，两者输出均逐字节
    不变（`chip-and-tool-counts` 只有 `tool-count n=1` 一行因 B 组差异而变）。
  - `tests/helpers/tui_snapshot/scenarios/tools.py` 新增 `_ok_ctx` 辅助：计数
    场景大多只需要「参数 + 结果文本」，避免每处重复三个关键字实参。
- 验证：`uv run pytest tests/tui` → 759 passed, 3 skipped；`uv run pytest` →
  2647 passed, 3 skipped（collected 2633 → 2650：+14 计数测试 +3 结构守卫）；
  `uv run ruff check .` → All checks passed；`uv run ruff format --check .` →
  589 files already formatted。快照对账见「快照结果」。复审修补后全部重跑，
  数字即上述值。
- 边界检查：`git status` 仅 `austere/tui/` 14 个源文件 + 新增 `messages/` 包、
  12 个测试/设施文件 + 1 个新增测试文件与两份文档（本台账、
  `v2_current_structure.md`）；`austere/core`、`austere/app`、`austere/api`
  零改动（`git status` 对三个目录确认为空）。打包无需改动：`setup.py` 的
  `austere/tui/**/*.py` glob 自动收新子包，`__init__.py` 按既有规则保持纯
  Python。/tmp 下的快照产物已删除，仓库内无产物、无临时脚本、无调试文件。
- 已处理问题：
  - 计划期把复数写法数错了。台账原记 3 套，实测 5 套——多出 if/else 双串与
    「恒复数」一整族。恒复数是最容易漏的一类：它没有任何"复数逻辑"的形状，
    就是一个普通字面量，grep 复数写法的正则永远抓不到它。找齐靠的是 AST 扫
    全部 f-string 再按「插值 + 空格 + 英文名词」筛，这个判据后来直接变成了
    守卫 ③。
  - JSON 喂入的计数会绕过单数分支。`text_count` 等工具的结果是外部 JSON，
    `data.get("characters", 0)` 可能是 `"7"` 这样的数字字符串，而 `"1" == 1`
    在 Python 里是假——不归一的话 `1 chars` 会从这一侧原封不动漏回来。
    `count_phrase` 因此带一个 `_as_count`：int 直用，纯数字字符串转 int，
    其余（`None`、非数字串）原样渲染并按 `other` 走，与本阶段之前逐字一致。
  - `web_fetch` 的 `Extracted-Characters` 一度写成 `int(characters)`。它是从
    响应头文本里 split 出来的，非数字时 `int()` 会抛，把整块渲染炸掉——今天
    的行为是原样打印。改回交给 `_as_count` 容错。
  - 守卫 ② 第一次运行就抓到一处真陈旧：`blocks/result.py` 的
    `result_block` docstring 仍以 `… N more line(s)` 举例。docstring 里的旧
    形态不是无害的——下一个人照着抄就复活了一套写法，所以守卫不给 docstring
    开口子。
  - `plural-forms-matrix` 初版按 0/1/2/5 四档打印，`background task` 与
    `exploration` 两行超过 100 列被折行，diff 会跨行错位。收为 0/1/2 三档
    （英语 one/other 两栏，三档已穷尽分支），并在场景注释里写明：接入带
    `few`/`many` 的语言时要按该 locale 的临界值补计数，否则新栏进不了快照。
  - 复审修补（提交前，用户代码复审）四条，均先复现再修：
    - 本记录「遗留风险」原写「目前全仓的 noun 实参都是字面量」——**不成立**，
      本阶段自己就引入了三处变量实参（状态栏 chip 的分组名、两处
      `read_only_tally_noun_key(label)`），它们全在守卫 ① 的静态收集之外，而
      `_READ_ONLY_TALLY` 里的名词键也没有任何断言管它们在不在目录里。今天七个
      键碰巧都在表内所以无可见错误，但照这条记录去判断「加一个 chip 分组或一个
      只读工具是否安全」会判错。选了「加断言」而不是只改措辞：
      `test_layout_counting.py` 新增两条——源表 `_READ_ONLY_TALLY` + `_GIT_TALLY`
      的名词/动作键对 `en.PLURALS`/`en.TENSES` 穷尽（真推导），chip 那条是手抄
      镜像并在注释里说明为什么只能手抄。风险条目按事实重写。
    - 新增快照场景的注释描述的是**改动前**的输出（`… 1 more line(s)`、
      `1 results`、「内联 `{'es' if}` 写法」等）。这些场景是在基线 A 上写的，
      合入后注释与实际渲染相反——而快照场景的注释正是下一个人判断「这一屏该
      长什么样」的依据，留着旧形态等于把被消灭的写法写进说明。7 处按现状改写。
    - 同族：`sheets/chip-and-tool-counts` 仍在本地手写 `f"{count} {key}s"` 并
      自称是「adapter 内联规则的对照」，但 adapter 已改走 `count_phrase`——手抄
      的对照不会跟着生产路径变，读起来却像在跟踪它。改为直接调
      `count_phrase`，四行 chip 输出逐字节不变（stash 出改动前源码重跑对账确认），
      表重新跟踪生产路径；`N tools 段现状：没有单数形式` 那句已过期，一并改写。
    - `count_phrase(grouped=True)` 对签名允许的 `str` 会抛 `ValueError: Cannot
      specify ',' with 's'`。签名写 `int | str` 且 `_as_count` 就是为外部 JSON
      的数字字符串而存在，`f"{count:,}"` 却只吃 int——当前唯一的 grouped 调用点
      有 `isinstance(total, int)` 守卫所以不可达，但第二个 grouped 调用点（同样
      来自 provider JSON）会炸掉整块渲染。改为只在 `_as_count` 读得出数时施加
      分隔，读不出数的东西本来也没有千位可分。
    - `messages/__init__.py` 对 locale 模块的健壮性不一致：`plural_category` 有
      `getattr` 兜底，`PLURALS`/`TENSES` 是直接属性访问。一份只提供部分表的
      locale 模块（**翻译进行到一半的常态形状**，也正是伪 locale 演示的形状）
      会在渲染期 `AttributeError`——而回退路径存在的理由就是这种形状。三者统一
      走 `getattr(..., {})` 并回退默认 locale，契约写进 `_LOCALES` 的注释，
      另加一条「只翻了一半的 locale 不崩」的测试。
- 偏差：与批准计划有三处出入。① 计划的 `sheets` 新表叫
  `count-phrase-matrix` 且要在基线 A 就位，实施中拆成两个——基线 A 只放
  `omitted-note-counts`（只喂默认名词，源码不随 API 变，所以它的差异一定是
  行为差异），全词形矩阵作为改动后新增的 `plural-forms-matrix` 单独出现
  （`Only in B`，无基线对照，不掺进逐条对账）。这比原方案更干净：原方案里
  同一个文件的 diff 会混着源码改动与行为改动。② 计划说渲染级新场景约 8 个，
  实际 12 个（`web_search` 与 `regex_match` 各把三种写法放进同一屏，
  `date_math`、`explore` 成本条另开）。③ 计划的 meta-test 落点写的是「三条
  断言」，实际结构守卫三条 + `test_layout_counting.py` 11 条；后者是行为测试
  不是结构守卫，独立成文件。三处都不改变阶段类别与验收结论。
- 遗留风险：
  - **守卫 ③ 的词汇表是「已登记的名词」**，所以一个全新的、不在
    `en.PLURALS` 里的名词（比如将来某个工具写 `f"{n} widgets"`）不会被拦。
    守卫 ① 只覆盖走了格式化器的那一侧。两条合起来的实际保证是「不会退回旧
    写法」，不是「不会出现新写法」——后者仍靠评审。
  - **`_plural_form` 缺键时原样返回 key**，运行期不报错。这是有意的（渲染
    层不该因为一个词条而崩），代价是缺键的那一处会永远单形态而不报错。守卫 ①
    只静态收**字面量** noun，全仓有三处是变量实参：状态栏 chip
    （`adapter._bottom_toolbar` 传分组名）与两处 read-only tally
    （`adapter`/`events` 传 `read_only_tally_noun_key(label)`）。这三条路径改由
    `tests/tui/test_layout_counting.py` 的两条源表断言补上：
    `_READ_ONLY_TALLY` + `_GIT_TALLY` 的名词/动作键分别对 `en.PLURALS` /
    `en.TENSES` 穷尽（真推导，加一个只读工具忘补词条即红）；chip 那条是**手抄
    镜像**（分组名在 adapter 里是五处内联字面量，没有可迭代的源表），加分组时
    要手动同步——去掉这份手抄要先把分组名提成 adapter 的一张表，属于 9D 拆
    `live/` 时的活。仍然没有守卫的是「变量 noun 来自这两张表之外的新来源」。
  - **D11 已被部分预定**。见决策表 D11 行：9C 若要改 JSON/gettext，词形数据
    也得跟着搬。
  - **`plural_category` 住在 locale 模块里**，形式上违反「目录存值、代码存
    规则」的字面表述。这是有意的：一个名词在 n=2 时用哪一栏是语言语法而非
    排版取舍，gettext 的 `Plural-Forms:` 头同样把它交给翻译者。已写进
    `messages/en.py` 的模块 docstring，阶段 12 修订层级表时应把这条一并写进
    正文的分工描述。
  - **千位分隔恒用 `,`**。按 locale 变化的数字分隔符明确在本次 i18n 范围之外
    （见「i18n 的范围边界」），但这意味着 `messages` 里已经有一处
    locale-sensitive 而不随 locale 变的输出。将来接入第二种语言时，
    `count_phrase(grouped=True)` 是第一个要回访的点。
- 下一阶段：按对调后的顺序是阶段 9D（有状态层物理分解，纯重构，快照零差异）。
  它的两个直接输入已就位：阶段 9 的 `EventStreamState` 与 `tui/replay.py`。
  开始前要先定三件事：① 三个包（`stream/`、`live/`、`controls/`）是分三个
  commit 还是三个子阶段；② `adapter.py` 渲染职责下沉需要的视图结构体长什么样
  （现有行构建方法直接读 `self`，这是台账早就登记的难点）；③ 测试是否跟随
  镜像目录——按 `doc/test_suite_migration.md` 裁量，若移动测试文件必须记
  node ID 守恒。另需知道：阶段 9 遗留的「20 余个仅测试消费的私有符号」
  import 路径会在 9D 集中失效（`_tool_tail_rows` 一个就有 13 处）。9C 的前置
  裁决 D5、D12、D13 仍未裁决，且它现在排在 9D 之后。

### 阶段 9D：有状态层物理分解（S10 其余部分）

- 日期：2026-08-14。
- 状态：已完成。
- 类别：纯重构（移动类）。
- 范围：三个有状态文件按目标结构拆包——`events.py`(1647) → `stream/`（11 个模块
  + 由 `tui/replay.py` 并入的 `replay.py`）、`adapter.py`(2107) 的 live region 与
  状态栏渲染 → `live/`(9 个模块)、`prompt.py`(678) 与 `input_app.py`(905) →
  `controls/`；adapter 的 ApprovalUI 关注点另抽为 `austere/tui/approval.py`（用户
  裁决，见「偏差」）；`input_app.py` 的 285 行键位绑定抽为
  `controls/input_keys.py`（用户裁决）；adapter 的问答向导装配下沉
  `controls/wizard.py`；随迁清除零消费者死常量 `_NO_VERTICAL_PANEL_BOX` 与随之
  无用的 `from rich import box`。明确不做（相邻但刻意未碰）：任何用户可见文案的
  外置（9C——本阶段一个字面量都没搬，只换了它们住在哪个文件）；`display.py` 与
  `clipboard.py`（职责单一，目标结构本就不拆）；拆 `TerminalAdapter` 这个类本身
  （见「文件规模」）；T5 大小写约定（未被任何阶段认领）；测试文件的移动（用户
  裁决不建镜像子目录）；core/app 一切（`austere/app/cli.py` 的
  `from austere.tui.adapter import TerminalAdapter` 一行不动）。
- 执行基线：提交 `be669a01`，分支 `feat/sub_agent`，开始时工作区干净。涉及源
  文件 4 个（`events.py` 1647、`adapter.py` 2107、`input_app.py` 905、
  `prompt.py` 678，合计 5337）。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-9d-A` → 166 场景 /
  329 产物。pytest collected：全仓 2650、`tests/tui` 762。
- 依赖决策：不依赖 D1–D21 的任何待裁决条目。计划期（2026-08-14）由用户作出的
  四项范围裁决：① 粒度取「一个 commit，包与包之间各做一次中途快照对账」；
  ② `input_app.py` 超阈值取「抽出 `controls/input_keys.py`」（另两个选项为
  「抽 `PanelNavigator`」与「不拆、记录内聚理由」）；③ 测试布局取「不建镜像
  子目录，只改 import」；④ adapter 阈值取「再抽 `austere/tui/approval.py`」。
  同期还顺带裁决了 9C 的四个前置项（D5、D11 剩余半问、D12、D13，见决策表），
  本阶段不使用它们。无未裁决项。
- 修改文件：
  - 新增：`austere/tui/stream/` 11 个模块（`__init__` 59、`state` 97、
    `commit` 38、`call_blocks` 224、`tool_events` 447、`read_batch` 279、
    `tool_output` 179、`paths` 90、`notifications` 128、`turn` 100、
    `dispatch` 255）；`austere/tui/live/` 9 个（`__init__` 31、`view` 44、
    `region` 96、`animation` 83、`head` 52、`tool_tail` 93、`overlays` 52、
    `panels` 214、`status` 177）；`austere/tui/controls/` 5 个
    （`completion` 38、`history` 55、`select` 187、`wizard` 518、
    `input_keys` 309）；`austere/tui/approval.py` 457。
  - 删除：`austere/tui/events.py`、`austere/tui/prompt.py`（一对多拆分，git 记
    为删除 + 新增）；`adapter._NO_VERTICAL_PANEL_BOX`（全仓零消费者）。
  - 移动：`austere/tui/replay.py` → `austere/tui/stream/replay.py`、
    `austere/tui/input_app.py` → `austere/tui/controls/input_app.py`（两处均经
    git 重命名保留）。未移动任何测试文件。
  - 修改：`austere/tui/adapter.py`（2107 → 1006）、`controls/__init__.py`；
    38 个测试/设施文件（import 与 monkeypatch 目标跟随）；
    `tests/integration/test_layer_boundaries.py` 的扫描名单；
    `doc/v2_current_structure.md` 的 `tui/` 目录树与 layer-boundary 描述。
- 消除的问题条目：
  - S10 全部消除。拆前超阈值的三个有状态文件——`events.py` 1647、
    `adapter.py` 2107、`input_app.py` 905——全部处理：前两个各自装着的多个关注点
    按「一个文件一个被读取的理由」拆开，第三个把键位绑定分出去后落到 627。
    `adapter.py` 仍在阈值之上但只剩一个关注点，理由见「文件规模」。
  - 不适用/未消除的条目：本阶段是纯搬迁，除 S10 外不认领任何 C/T/I 条目；
    T12（文案外置）明确留给 9C。
- 建立的不变量：
  - 不变量 14「一个文件一个被读取的理由」在有状态层成立：读取成本实测（阶段 0
    留的要求，2B 已做过一轮）——改 live 工具尾巴 2107 → 93
    （`live/tool_tail.py`）、改只读批次折叠 1647 → 279（`stream/read_batch.py`）、
    改审批面板 2107 → 457（`approval.py`）、改输入框键位 905 → 309
    （`controls/input_keys.py`）。
  - 不变量 4/5/6 的守卫自动覆盖三个新包，且不变量 6 的**覆盖面实质扩大**：
    `test_event_stream_state_lives_on_the_state_object` 由「只扫 `events.py` 一个
    模块」改为「扫整个 `stream/` 包」，断言模块级可变量集合恰为
    `{stream.state._STATE, stream.dispatch._HANDLERS}`。这正是拆包本身要防的事：
    多一个模块级可变量，进程级全局就变成跨模块全局。
  - 四条断言逐条红测（先造违规、看它报对了哪一条、再还原）：① `stream/turn.py`
    加函数内 `from austere.tui.screens import …` → `function-level austere.tui
    imports`；② `screens/notices.py` 加 `import austere.tui.stream.dispatch` →
    `import cycles: … screens -> stream.dispatch -> screens`；③ `live/panels.py`
    加 `from austere.tui.stream.state import _ReadOnlyToolCall` →
    `cross-package private imports`；④ `stream/commit.py` 加
    `_stray_cache: dict = dict()` → `unexpected module-level mutable state`。
    「同目录兄弟模块互读私有名放行」这一条不需要单独造红测：三个新包内部大量
    这样用（`dispatch` 读 `tool_events._on_*`、`region` 读
    `animation._execution_row`、`input_app` 读 `input_keys`），全绿即是证明。
- 快照结果：纯重构，**零差异**。166 场景 / 329 产物，`diff -r /tmp/tui-9d-A
  /tmp/tui-9d-B` 无输出；再生成一次 `/tmp/tui-9d-B2` 与 B 逐字节一致（进程间
  稳定）。阶段内另做了四次中途对账（`stream/` 后、`controls/` 后、`live/` 后、
  `approval.py` 后），均零差异，因此任何一步引入的差异都能定位到那一步。
- 文件规模：新增文件最大 `controls/wizard.py` 518、`approval.py` 457、
  `stream/tool_events.py` 447，全部低于 800 阈值。`austere/tui/` 由 41 个文件
  11728 行变为 69 个文件 12364 行（+636，为 28 个新实现文件重复的 import 头与
  docstring 固定开销；2B 的同类开销为 +382）。无已拆分文件回长。
  - **超阈值文件一个：`adapter.py` 1006**（2107 → 1006，−52%）。保持内聚而不
    继续拆的理由：剩下的是**一个**关注点——`RunEventSink` / `PromptIO` /
    `ApprovalUI` 三个协议的方法体、turn 生命周期与重绘 ticker、以及它们共用的
    会话状态。要再降到 800 以下只能拆 `TerminalAdapter` 这个类本身（唯一够大的
    整块是 PromptIO 那 250 行），而 `read_submission` / `read_prompt` /
    `_select_prompt` / `_modal` / `interactive_session` 与 `_begin_turn` /
    `_end_turn` / `_turn_active` 是互相调用的一套状态机，拆开就是把状态机的两半
    放进两个文件，比一个大文件更难读。S10 对 adapter 的指控是「协议实现 + live
    region 渲染 + 状态栏 + 动画 + 问答装配」五个互不相干的关注点，那一条已经
    关闭。
  - 与批准计划的数字出入：计划估 adapter 抽完 approval 后约 720，实际 1006。
    低估来自剩余方法的注释与 docstring 密度（本仓的注释占比很高，按 AST 的语句
    体量估算会系统性偏低）。见「偏差」。
- 测试变更（本阶段无外观变更，测试改动全部是路径/符号跟随，唯一的行为性改动是
  结构守卫的覆盖面扩大）：
  - 38 个测试/设施文件的 import 跟随。集中失效点如阶段 9 所预告：
    `_tool_tail_rows`（13 处）→ `live.tool_tail`，`_execution_row` /
    `_shimmer_fragments` / `_pulse_bullet_fragment` / `_PULSE_PERIOD` →
    `live.animation`，`_read_batch_rows` / `_web_activity_rows` →
    `live.overlays`，`_TASK_PANEL_GLYPHS` → `live.panels`，
    `_context_status_fragments` → `live.status`，`_clamped_command_lines` /
    `_tool_count_segments` → `live.tool_tail` / `live.head`，`_DONE_WORDS` /
    `_background_clause` → `stream.turn`，`_HANDLERS` → `stream.dispatch`，
    `_ReadOnlyToolCall` / `_ToolOutputWindow` → `stream.state`，
    `_shorten_display_path` 一族 → `stream.paths`，`_render_tool_output_window`
    → `stream.tool_output`，`_defer_call_block` → `stream.call_blocks`，
    `build_select_app` / `build_question_wizard_app` / `create_input_history` /
    `ReplInputController` / `PanelNavState` → `controls`，`print_run_replay` 与
    其余公开 API → `stream`。
  - monkeypatch 目标跟随：`austere.tui.adapter.shutil.get_terminal_size` →
    `austere.tui.live.status.shutil.…`（4 处）；`austere.tui.events.os.*` /
    `os_path.expanduser` → `austere.tui.stream.paths.…`（8 处）；
    `austere.tui.prompt.create_input_history` /
    `austere.tui.input_app.create_input_history` → `controls.history` /
    `controls.input_app`（conftest 与快照 harness 各一组）；
    `v2_adapter.suppress_next_write_result_detail` → `v2_approval.…`（3 处）。
  - 因签名跟随而改的调用点：`test_task_panel.py` 的
    `frontend._task_panel_rows()` / `frontend._subagent_panel_rows()` 改为
    `task_panel_rows(frontend._live_region_view().task_panel)` /
    `_subagent_panel_rows(frontend._live_region_view().subagent_rows)`——面板
    渲染下沉后是纯函数，行数据由视图结构体喂入。断言一字未改。
  - `tests/integration/test_layer_boundaries.py`：`_TUI_CONSUMER_PACKAGES` 补
    `stream`、`live`、`controls` 三个包，固定条目由 `adapter.py`/`events.py`
    改为 `adapter.py`/`approval.py`。
  - `tests/tui/test_tui_structure.py`：状态归属守卫改扫全包（见「建立的
    不变量」），`__all__` 因是门面导出列表而非携带状态被显式排除。
  - 快照设施：`harness.py` 与 4 个场景文件的 import/patch 目标更新，**场景语义
    与场景数零改动**（166 场景前后一致）。
- 验证：`uv run pytest tests/tui` → 759 passed, 3 skipped；`uv run pytest` →
  2673 passed, 3 skipped（collected 2650 → 2676）；`uv run ruff check .` → All
  checks passed；`uv run ruff format --check .` → 612 files already formatted。
  快照对账见「快照结果」。
  - collected 增量逐项对账：+26 **全部**来自 layer-boundary 的参数化名单由 20 条
    变为 46 条（`test_tui_does_not_reach_into_runtime_or_history_objects` 的
    参数化 ID 即文件路径）。`tests/tui` 的 762 前后不变——本阶段没有新增或删除
    任何测试。
  - facade 可用性验证（移动类附加要求）：脚本逐包 import 九个包根的全部再导出
    符号（`stream` 16、`live` 7、`controls` 14、`screens` 17、`blocks` 10、
    `tools` 9、`layout` 22、`markdown` 5、`messages` 5），断言
    `len(_REGISTRY) == 42`，并确认 app 侧入口 `austere.tui.adapter.TerminalAdapter`
    可用；grep 确认全仓（历史台账除外）无 `austere.tui.events` /
    `austere.tui.prompt` / `austere.tui.input_app` / `austere.tui.replay` 残留
    引用。
  - 打包验证：`uv run python scripts/build_wheel.py` 通过——28 个新子模块全部
    编译为平台 `.so`（`stream/` 11、`live/` 8、`controls/` 6、`approval` 1 等），
    三个新包的 `__init__.py` 保持明文，wheel 校验器通过（产物已 `clean_build`
    清理）。`setup.py` 的 `austere/tui/**/*.py` glob 自动收新子包，无需改动。
- node ID 守恒（移动类附加要求）：未移动任何测试文件，node ID 守恒项不适用
  ——依据 AGENTS.md「mirror per behavior, not per directory」与阶段 2B 先例
  （拆了五个包也未建测试子目录），源码内部拆包不构成建测试子目录的理由（用户
  在计划期确认）。唯一 node ID 变化单列：
  `test_tui_does_not_reach_into_runtime_or_history_objects` 的参数化 ID 即文件
  路径，随扫描名单由 20 个变为 46 个（含 +26 收集数）。
- 边界检查：`git status` 仅 `austere/tui/`（4 个源文件删除/移动 + 28 个新增
  + 2 个修改）、38 个测试/设施文件与两份文档（本台账、`v2_current_structure.md`）；
  `austere/core`、`austere/app`、`austere/api` 零改动（`git status` 对三个目录
  确认为空）。/tmp 下的快照产物与 dist/build 产物已删除，仓库内无产物、无临时
  脚本、无调试文件。
- 已处理问题：
  - **`live/status_row.py` 与它导出的 `status_row()` 同名，把子模块从包命名
    空间里挤掉了。** `live/__init__.py` 的 `from austere.tui.live.status_row
    import status_row` 会把 `austere.tui.live.status_row` 这个属性从「子模块」
    覆写成「函数」，于是 monkeypatch 的点名寻址
    （`austere.tui.live.status_row.shutil.get_terminal_size`）当场
    `ModuleNotFoundError`。改法是把模块改名为 `status.py`（与目标结构草图的
    `status_row.py` 有出入，理由写在文件 docstring 里）；顺带消掉了
    `status_row.status_row` 这个结巴调用。
  - **`controls/input_keys.py` 不能 import `ReplInputController` 做类型标注。**
    边是 `input_app → input_keys`（是它来调这个工厂），反向 import 就成环；
    `if TYPE_CHECKING:` 也不行——结构守卫收模块级 `ImportFrom` 时不看它在不在
    条件块里（这是有意的：那正是能悄悄成环的写法）。改为不标注参数类型，把
    「`controller` 是什么」写进 docstring。同源问题还有 `_PauseSignal`：它被
    键位层 raise、被 controller 的 run loop 捕获，两边都要看见——改为 controller
    出一个 `_pause_signal()` 把实例交出来，而不是新开一个三行的共享模块。
  - **`_coerce_nonnegative_int` 被两侧同时需要。** 它随状态栏下沉到 `live/`，
    但 adapter 的 `_context_status()` 兜底分支也要用它（会话查询失败时从
    `_status` 字典拼 `ContextStatusView`，那三个字段声明是 int）。跨包 import
    私有名会被守卫拦下，复制一份又违反「单一实现」——改为在 `live/status.py`
    公开为 `coerce_nonnegative_int` 并经门面导出。
  - **`_NO_VERTICAL_PANEL_BOX` 是死常量。** 拆 `live/` 时逐个常量找归属才发现
    它全仓零消费者，连带 `from rich import box` 也只为它存在。按阶段 2B「随迁
    清除零消费者死符号」的先例删除（外观零差异，快照已证）。
  - 结构守卫的状态归属断言第一次跑就红在 `stream.__all__` 上：门面的导出列表
    是个 list 字面量，形状上与「模块级可变状态」一模一样。判据补一条 dunder
    排除，理由写在代码注释里——`__all__` 是导出清单，不是跨事件携带的状态。
- 偏差：与批准计划有五处出入。
  ① **`adapter.py` 落在 1006 行而不是计划估的约 720**，仍在 800 阈值之上。
  原因与不继续拆的理由见「文件规模」，这条不改变阶段类别与验收结论，但计划里
  「两者都在阈值下」那句话没有兑现。
  ② **`stream/__init__.py` 只做再导出，分发表与 `on_event_v2` 落在
  `dispatch.py`**——目标结构草图写的是「`__init__.py` 承载 dispatch 表与
  on_event 入口」，与不变量 14「根 `__init__.py` 只做 facade 与再导出，不放
  实现」直接冲突，按 2B 先例取后者。
  ③ **`live/status_row.py` 改名 `live/status.py`**（命名空间冲突，见「已处理
  问题」）。
  ④ **目标结构树之外新增两个模块**：`controls/completion.py`（`V2CommandCompleter`
  被 adapter 与 input_app 双消费，塞进任一方都是错的归属）与
  `live/head.py`（`live_head` / `tool_count_segments` 被 tool_tail 与 panels
  共用，草图未给它家）。
  ⑤ **`austere/tui/approval.py` 的抽取本身**偏离目标结构「审批分支留 adapter」
  一句——这是计划期由用户裁决的，理由是阈值与「一个文件一个被读取的理由」；
  代价是审批流程函数要经 `ui` 回调 adapter 的内部成员（与
  `controls/input_keys.py` 之于 `controls/input_app.py` 同形，同目录兄弟模块，
  结构守卫按目录放行）。
- 遗留风险：
  - **`adapter.py` 仍超阈值（1006）**，且它是本次之后 TUI 里唯一超阈值的文件。
    下一次它再长，就没有「五个关注点」这种便宜的拆法了——只能拆类。
  - **`approval.py` 与 `controls/input_keys.py` 都靠「同目录兄弟模块读对方私有
    成员」成立。** 结构守卫只管 import、不管属性访问，所以 `ui._select_prompt`
    这类调用没有任何自动保护：adapter 改私有方法名时，红的是测试而不是守卫。
    这是把大文件拆开必付的代价，登记在案。
  - **`stream/` 的 12 个模块之间大量互读私有名**（`dispatch` 读 `tool_events`
    的 8 个 handler、`tool_events` 读 `call_blocks` 的 6 个函数）。守卫按目录
    放行是对的（它们本来就一起被读、一起被改），但这意味着包内的依赖方向只靠
    评审——今天的方向是 `dispatch → tool_events/notifications/turn →
    call_blocks/read_batch/tool_output → commit/state/paths`，无环，加边前要
    自己确认。
  - **`EventStreamState` 仍是进程级单例**（阶段 9 的原风险不变，且拆包没有改善
    它）：真要跑两个并发会话，`get_event_stream_state()` 得先有会话上下文。
  - **层级表与实际依赖的那处不符仍在**（阶段 9 登记的观察）：`screens/`、
    `blocks/`、`tools/`、`stream/`、`live/` 都 import `display`，而层级表把
    `display` 记在 ④。9D 之后 `live/` 也加入了这批消费者，建议阶段 12 按
    「服务层」修订层级表时一并处理。
  - **`controls/wizard.py` 518 行里有一半是中文文案**。9C 会把它们搬进
    `en.MESSAGES`（D5 已裁决逐字节先入默认目录），届时这个文件会明显变短，但
    阶段 11 才真正解决 T6。
- 下一阶段：阶段 9C（文案目录与 locale 解析接口，纯重构，快照零差异）。四个
  前置裁决 D5 / D11 / D12 / D13 已在本阶段计划期一并落定（见决策表），可以直接
  开始。9D 给它留下的直接好处是作业面：171 处字面量此前集中在五个大文件，现在
  散在约 20 个小文件里，可以按包一包一对账；文案 key 的命名空间也直接按
  `stream.*` / `live.*` / `controls.*` / `screens.*` / `tools.*` 这套最终布局
  组织。开始前需要重新精确清点字面量（阶段 0 的 171 处是启发式统计），并把
  `layout/naming.py` 的 44 条工具显示名按 D13 明确排除在外。

### 阶段 9C：文案目录与 locale 解析接口（T12）

- 日期：2026-08-14。
- 状态：已完成。
- 类别：纯重构。
- 范围：把 TUI 全部用户可见的整句条目迁入 `austere/tui/messages/en/catalog.py`
  （235 条），补上 `messages.text(key, /, *, locale=None, **params)` 访问器与两级
  回退，并把 `messages/en.py` 拆成 `messages/en/` 包（词形一节、文案一节）。渲染
  层只持有 key；三条新守卫把「渲染层不再持有用户可见字面量」变成静态可检查的
  棘轮。**明确不做**（相邻但刻意未碰）：
  - 工具显示名（D13 已裁决不可翻译，`layout/naming.py` 的 44 条原样留在渲染层）；
  - locale 的**来源接线**（D12 已裁决为 `~/.austere/setting.json` 的运行期 knob，
    但接线要改 `app/config.py` 与 `cli.py`，越出本阶段「不改 core/app」的边界，且
    本次不交付第二种语言、接了无处验证）；
  - 第二种语言的翻译，以及 wizard 中文批次的归位（D5 裁决逐字节先入默认目录，
    T6 留给阶段 11）；
  - `austere/core` 与 `austere/app` 的字符串（范围外）。
- 执行基线：提交 `01f78cc9`，分支 `feat/sub_agent`，工作区干净。本阶段涉及
  `austere/tui/` 33 个源文件（迁移点分布见下）+ `messages/` 4 个文件；快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-9c-A` → 166 场景 /
  329 产物；`tests/tui` 762 items，全仓 2676 items（2673 passed / 3 skipped）。
- 依赖决策：D5（2026-08-14，默认 locale = `en`，wizard 中文条目逐字节先入默认
  目录）、D11（2026-08-14，文案条目与词形数据同形，模块内常量表 + 访问器）、
  D12（2026-08-14，来源定为 setting.json knob，本次不接线）、D13（2026-08-14，
  工具显示名不可翻译）。四条在阶段 9D 计划期一并落定，本阶段开始前无未裁决项。
- 修改文件：
  - 新增：`austere/tui/messages/en/__init__.py`（locale 包门面，只做再导出）、
    `austere/tui/messages/en/catalog.py`（`MESSAGES`，235 条）、
    `tests/tui/test_messages.py`。
  - 移动：`austere/tui/messages/en.py` → `austere/tui/messages/en/wordforms.py`
    （git 识别为重命名，内容除 docstring 末段与新增 `fetch` 时态外未变）。
  - 修改（源码 33 个）：`adapter.py`、`approval.py`、`clipboard.py`、`display.py`、
    `messages/__init__.py`、`blocks/diff.py`、`controls/{input_app,select,wizard}.py`、
    `layout/counting.py`、`live/{animation,overlays,panels,status}.py`、
    `screens/{banner,listings,notices,replay}.py`、
    `stream/{dispatch,notifications,read_batch,tool_events,tool_output,turn}.py`、
    `tools/base.py`、`tools/renderers/{execution,filesystem,interaction,plan,subagent,utility,web}.py`。
  - 修改（测试 4 个）：`tests/tui/test_tui_structure.py`（新增守卫）、
    `test_display.py`、`test_events_stream_lifecycle.py`、`test_input_app_turn_markers.py`
    （跟随被目录化的模块级词表，见「测试变更」）。
  - 删除：无。
- 消除的问题条目：
  - **T12**（用户可见字符串无文案目录）：235 条整句进 `en.MESSAGES`，渲染层只
    持有 key。阶段 0 的「约 171 处」是四类模式的启发式统计，本阶段重新精确清点
    并更正为三级数字：全 `austere/tui` 非 docstring 字符串字面量 **3760** 处；
    排除标识符表（`theme.py` / `controls/style.py` / `blocks/lang.py` /
    `layout/naming.py` / `messages/`）与字典键、下标键、比较、`style=` 实参后
    **584** 处；其中判为自然语言（含 CJK，或含空格且有 ≥2 个字母词；排除
    docstring、`raise` 消息、正则、>200 字符的外部脚本）**248** 处。实际迁入 235
    条——两个数字不等是因为目录合并了重复条目（`(no arguments)` 三处一条、
    `exit {code}` 四处一条、`(no reason)` 两处一条…），同时补进了低于自然语言
    阈值的 1 词短标签（`(empty)`、`new file`、`no matches`、`+{count} more`）。
  - **计划内但未消除**：无。
- 建立的不变量：
  - **不变量 12「文案在目录里成句」**：由三条静态守卫守住——
    `test_message_keys_are_all_in_the_catalog`（`messages.text()` 的字面量 key 与
    f-string 键、以及 `*_KEYS` 元组里的键必须在 `en.MESSAGES`）、
    `test_no_orphan_message_keys`（目录里每条都得有人引用）、
    `test_no_prose_literals_in_the_render_layer`（棘轮：渲染层不得再出现自然语言
    字面量，例外逐条写进 `_ALLOWED_NON_MESSAGE_TEXT` 并附理由）。f-string 键
    （`f"approval.menu.{name}.label"`）编成**两端锚定**的正则而不是只取静态前缀
    ——后缀 `.label` 同样是写错就上屏的地方，只取前缀那一版对写错后缀不报红。
  - **目录模板本身可渲染**：`test_every_catalog_template_renders`（在
    `tests/tui/test_messages.py`）对每条条目做一次全参数缺席的 format。一条带
    未转义 `{` 的条目本来只有跑到那个界面才会抛 `ValueError`；这条冒烟同时钉住
    花括号转义与格式说明符在缺参路径上的可渲染性。
  - **不变量 11 的覆盖面补口**：`test_no_bare_counted_nouns_outside_the_formatter`
    只扫 `JoinedStr`，文案搬进目录后会变成普通 `str` 从它底下溜走；新增
    `test_no_bare_counted_nouns_in_the_catalog` 同判据扫 `MESSAGES` 的**值**。
  - 四条守卫逐条做了红测（改坏 key、加孤儿条目、在 `live/overlays.py` 塞一句
    内联文案、在目录里写 `{n} files`），各自只让对应的一条报红，随后原样恢复。
- 快照结果：零差异。166 场景 / 329 产物，`diff -r /tmp/tui-9c-A /tmp/tui-9c-B` 无
  输出；再生成一次与 B 逐字节一致（进程间稳定，成功词与流式状态词都走
  `rotate_word` 的随机轮换，这一条是它们没有漂移的证据）。四个迁移组各做了一次
  中途对账（B1–B4），每组均为零差异。
- 文件规模：本阶段最大产出 `messages/en/catalog.py` 302 行。`austere/tui/` 由 69
  文件 12364 行变为 71 文件 12896 行（+532，主要是目录条目本身与访问器的
  docstring）。超过 800 行阈值的仍只有 `adapter.py`（1006 → 1014，本阶段净增 8
  行，理由沿用 9D 记录：协议实现与 turn 生命周期编排是同一个被读取的理由）。
  没有已拆分文件重新长回阈值以上。
- 测试变更：
  - `test_input_app_turn_markers.py` / `test_events_stream_lifecycle.py`：由导入
    `stream.turn._DONE_WORDS` 并 `word.capitalize()` 改为导入 `_done_words()` 并
    直接断言 `f"✓ {word}"`。原因是词表进了目录、目录直接存显示形，
    `.capitalize()` 随之消解（见「偏差」）。断言的语义与覆盖面不变。
  - `test_display.py`：`_STREAM_STATUS_WORDS` → `_stream_status_words()`，同一原因
    （模块级词表不能在 import 期固化 locale），3 处断言只换取值方式。
  - 新增 `tests/tui/test_messages.py`（13 项）：覆盖缺 key 的两级回退、未注册
    locale 归一、只翻一半的 locale 逐 key 回退且缺词形表不抛、具名占位符、缺参
    保留 `{name}`、**带格式说明符的条目缺参同样保留 `{rate:.0%}`**、多余参数被
    忽略、目录里的格式说明符生效、`key` 仅位置形参、全条目 format 冒烟。
  - 新增 4 条结构守卫（见「建立的不变量」）。
- 验证：
  - `uv run pytest tests/tui`：776 passed / 3 skipped（基线 759 / 3），collected
    由 762 增至 779。
  - `uv run pytest`：2690 passed / 3 skipped（基线 2673 / 3）。collected 由 2676
    增至 2693，+17 逐项对账：`test_messages.py` 13 项 + 结构守卫 4 项，无其他增减。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过（616 文件已
    格式化）。
  - facade 可用性：脚本 import `austere.tui.messages` 的全部 `__all__` 符号，并
    确认 `messages.en` 仍以模块属性形式提供 `PLURALS` / `TENSES` / `MESSAGES` /
    `plural_category`，且 `en.MESSAGES is catalog.MESSAGES`、
    `en.PLURALS is wordforms.PLURALS`（门面只做再导出，没有第二份数据）。
  - 打包：`uv run python scripts/build_wheel.py` 成功，产物含
    `austere/tui/messages/en/{catalog,wordforms}.cpython-312-darwin.so` 与保持
    明文的两个 `__init__.py`；随后 `clean_build.py --include-dist` 清理。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零改动；
  无遗留快照产物、临时脚本或调试文件（清点脚本只落在 `/tmp`）。
- 已处理问题：
  - **`text` 与局部变量撞名**。计划期原打算 `from austere.tui.messages import
    text`，但 `text` 在恰好要改的那批文件里已经是局部变量/形参名（
    `tools/renderers/{interaction,utility,web,subagent}.py`、`tools/base.py`、
    `blocks/{diff,result}.py`、`clipboard.py`、`console.py`、`adapter.py` 等 15+
    处），直接导入会被遮蔽。改成 `from austere.tui import messages` +
    `messages.text(...)`：`messages` / `msg` 在 `austere/tui/` 内零占用（已 grep
    确认）。副作用是静态图上多出一条指向根包 `austere.tui` 的边，根 `__init__.py`
    是空文件、无出边，不可能成环。
  - **`key` 形参与 `{key}` 占位符撞名**。wizard 的非 tty 回退提示带一个 `{key}`
    占位符，`messages.text("…", key=custom_index)` 当场抛
    `TypeError: got multiple values for argument 'key'`。改成把 `key` 声明为
    **仅位置**形参（`def text(key, /, *, locale=None, **params)`），一次修好这一
    类问题；`test_messages.py` 有对应用例钉住。
  - **缺参兜底在带格式说明符的条目上失效**（复审发现）。`_LenientParams.
    __missing__` 首版返回一个普通 str，而 `format_map` 会把 spec 交给值自己的
    `__format__`——`"cache {rate:.0%}"` 缺参时抛
    `ValueError: Unknown format code '%' for object of type 'str'`，正好在类
    docstring、`text()` docstring 与 `test_messages.py` 都宣称「不该炸掉整块
    渲染」的那条路上崩掉。当时唯一带 spec 的条目在
    `renderers/subagent.py` 有 `isinstance(rate, (int, float))` 兜底，所以线上
    不可达，但契约与守卫都在鼓励继续往目录里写格式说明符。改成返回一个自带
    `__format__` 的 `_MissingParam`，把 spec 原样写回占位符（`{rate:.0%}`）；
    两条测试（缺参 + 全条目 format 冒烟）钉住这一格。原因是两条既有用例只覆盖
    了「无 spec + 缺参」与「有 spec + 传参」，交叉的那一格没测。
  - **棘轮守卫的四轮误报**。首版把样式属性串（`bold underline`、
    `noreverse noinherit`、`default on {}`）、f-string 的字面量段、`class:` 前缀
    的样式 token 与 `[exit code:` 的解析正则全当成了文案。逐条按**类别**而不是
    逐字符串排除：豁免 `theme.py` / `controls/style.py` 两个样式表模块（同
    `_WORDFORM_MODULES` 对词形数据的豁免）、跳过 `JoinedStr` 的子 `Constant`
    （整条已按还原文本判过一次）、跳过 `class:` 前缀，正则进白名单。
- 偏差：
  - **访问器写成 `messages.text(...)` 而不是计划里的 `text(...)`**——理由见
    「已处理问题」第一条。
  - **顺带消解了 `stream/turn._choose_done_word` 的 `.capitalize()`**。计划里没
    这一条：词表进目录后，目录直接存显示形（`Done` / `Wrapped up` / `All set`）
    比存小写再由渲染层做大小写变换更正确——大小写是 locale 敏感操作（土耳其语
    i），属不变量 11「形态不硬编码」的同族。输出逐字节不变，
    `state.last_done_word` 改存显示形（内部值，`rotate_word` 的去重语义不变）。
    **`live/animation._execution_row` 的首字母大写规则则保留**：它作用于异质
    label（含 `safety · Read` 这种合成串），是通用排版规则不是词条形态，因而
    `display.py` 的状态词按原样存小写。两处的判据差别写在目录的分节注释里。
  - **`_web_activity_label` 的 `Searching` / `Fetching` 走词形表而不是文案目录**。
    `TENSES` 已经存着 `search` 的现在分词（只读批次浮层在用），把同一个词在
    `MESSAGES` 里再存一份是第二份实现（不变量 3）。改为 `messages.tense_forms()`
    并给 `TENSES` 补一条 `fetch`。
  - **`cancel_hint` 的默认值由 `"cancel"` 改为 `None`**（`adapter._select_prompt`
    与 `controls/select.build_select_app` 两处）。默认值在 import 期求值，写成
    `messages.text(...)` 会把 locale 固化；改为 `None` 并在使用点解析。既有的
    `cancel_hint="defer"` 调用与测试不受影响。
  - **`_request_bash_approval_choice` / `_request_exit_plan_approval_choice` 的
    `menu_title` 默认值由 `"select an action"` 改为 `""`**。同一理由，且这个默认
    值本就是死的——两个调用点都显式传 `menu_title=`（已 grep 确认全仓仅此两处）。
- 遗留风险：
  - **棘轮守卫的覆盖上限**。判据是「含 CJK，或含空格且有 ≥2 个字母词」，所以 1
    词短标签（`(empty)`、`new file`、`no matches`）本阶段照样迁移了，但**不被守卫
    守住**：后续新增一个这样的内联标签不会报红。放宽阈值会把大量 `key=value`
    字段名、单位读数和工具/事件标识符卷进来，白名单的信噪比会垮掉。
  - **`*_KEYS` 命名约定是可检查性的唯一依据**。从变量取键的两处（`stream/turn`
    的成功词、`display.py` 的状态词）之所以能被守卫认出，靠的是键存在模块级
    `*_KEY` / `*_KEYS` 元组里。换个变量名就静默失去覆盖。
  - **动态拼 key 的族只被两端锚定，中段仍是软肋**。`_menu_row`（approval）、
    `_field`（listings）、`_hint`（wizard）、`_panel_keys_hint`（live/panels）、
    `_rollback_scope_row`（adapter）把后缀拼进 key，守卫把 f-string 编成
    `^approval\.menu\.[^.]+(?:\.[^.]+)*\.label$` 这样的模式——前缀与后缀写错
    都报红，但**中段传错一个后缀值**（`_field("grpah")`）静态判不出，运行期表现
    为把点分 key 直接上屏。要堵住它得在守卫里内联解析这几个 helper 的调用实参，
    成本远高于收益；这几处的齿因而比别处稀。
  - **CJK 标点仍在渲染层**。`tools/renderers/interaction.py` 的 `"："`（问题与
    答案之间）与 `controls/wizard.py` 的 `"；"`（多答案连接）按「分隔符是排版
    原语」留在代码里，但它们是**随语言变的**标点，与 `LABEL_SEP` 不同族。两者都
    不触发棘轮（全角标点不在 `U+4E00–U+9FFF`），阶段 11 处理 wizard 文案归属时
    应一并裁决。
  - **wizard 的选择标记字形未进 `GLYPHS`**。`☑ ☐ ◉ ○ ▌ ⚠` 仍是 `wizard.py` 里的
    内联字面量（阶段 3A 的 token 化没覆盖到），本阶段按「字形是标识符」放过。
  - **模型侧通道与 UI 通道的同串分叉**。`adapter.py` 的
    `feedback="user question canceled"`（喂回模型）留在渲染层，而
    `tools/renderers/interaction.py` 的同名兜底文案进了目录。翻译后两者会分叉——
    这是有意的（前者进模型上下文与持久化，同 D13 对审计记录的顾虑），但读代码
    时容易误判成漏迁。
- 下一阶段：阶段 10（交互约定统一，外观变更）。它依赖 D6（`/messages` 与
  `/tools` 是否继续显示原始工具名、如何标明这是 debug 视图）与 D7（列表导航越界
  统一为循环还是钳位），两条**均未裁决**，开始前必须先裁决。本阶段给它留下的
  直接好处是：提示文案已全部在目录里成条（`screens.banner.hint.*` /
  `controls.select.hint.*` / `controls.wizard.hint.*` / `live.panel.keys.*`），
  改措辞不再需要动渲染代码；同时也留下了 D6 的一个新事实——历史条目的种类名与
  角色名（`user` / `assistant` / `tool` / `summary` / `artifact`）按「与数据里的
  `item.role` 同词汇」被排除在目录之外，D6 若裁决把这些屏标成 debug 视图，这个
  排除正好对齐；若裁决把它们产品化，则要连同 `item.role` 的渲染一起处理。

### 阶段 10：交互约定统一（I1、I2、I4、I5）

- 日期：2026-08-14。
- 状态：已完成。
- 类别：外观变更。
- 范围：三个无文本缓冲的列表控件收敛到同一套导航约定（`hjkl` + `1-9` + 越界
  钳位 + `Space` 仅多选勾选），键位名收进新建的 `austere/tui/keys.py` 单点并
  由目录以占位符引用，banner 与 `/help` 按 D23 重排，`/messages` 与 `/tools`
  按 D6 加屏级说明。**明确不做**（相邻但刻意未碰）：
  - T5 的另一半——`DANGEROUS` 全大写、section rule 与状态词小写、工具标签
    PascalCase（用户裁决只认领键位名那一半，见 T5 行的认领范围注）；
  - `x`×2 的 kill 语义、kill 确认按 task_id 键控、面板模态与 Esc 分层解绑
    （交互结构不在本阶段口径内，本阶段只动「怎么走这张列表」）；
  - wizard 的输入能力与中文文案归位（I3、T6，归阶段 11）；
  - locale 来源接线（D12 已裁决、仍未接线）；
  - `core` / `app` 一切。
- 执行基线：提交 `0d2efd5e`，分支 `feat/sub_agent`，开始时工作区干净。
  `austere/tui/` 71 文件 12923 行。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-10-A` → 166 场景 /
  329 产物。pytest collected：`tests/tui` 779、全仓 2693（2690 passed /
  3 skipped）。
- 依赖决策：D6（2026-08-14，保留原始名 + 屏级标记）、D7（2026-08-14，统一
  钳位）、D22（2026-08-14，键位名 Title case + 裸箭头对，新登记）、D23
  （2026-08-14，单一键位表 + `/help` 列全，新登记），以及 I1 其余三轴的形态与
  T5 的认领范围，均于本阶段计划期由用户裁决。开始前无未裁决项。
- 修改文件：
  - 新增：`austere/tui/keys.py`（98 行）、`tests/tui/test_keys.py`。
  - 修改（源码 11 个）：`approval.py`、`controls/{input_app,input_keys,select,
    wizard}.py`、`live/{animation,panels}.py`、`messages/__init__.py`、
    `messages/en/catalog.py`、`screens/{banner,listings}.py`。
  - 修改（测试 5 个）：`test_tui_structure.py`（守卫扩展 + 两条新守卫）、
    `test_panel_kill.py`、`test_prompt_question_wizard.py`、
    `test_prompt_select_app.py`、`test_status_chips.py`。
  - 删除 / 移动：无。快照场景文件零改动（见「偏差」）。
- 消除的问题条目：
  - **I1**（三套导航语义）：四轴逐条收敛。vim 键——`hjkl` 与方向键在
    select / wizard / 面板三处指向**同一个 handler 对象**（没有第二份行为可
    漂移）；数字快选——面板补上 `1-9`；越界——四个表面统一钳位（下条）；
    `Space`——只在多选表的选项行切换勾选，单选题、自定义输入行、「下一题」行
    与提交步都不动作。计划期核实更正两条已写回 I1 行：原表 vim 一栏的顺序有
    误，以及状态栏芯片是未列入的第四个同轴表面。
  - **I2**（提示排版三套）：D22 落地。`←/→` → `←→`、`esc close` → `Esc close`、
    banner 全小写 → Title case。键位名只在 `keys.py` 写一次。
  - **I4**（提示与绑定不同步）：D23 落地。banner 补两条，`/help` 增设键位节
    列全 13 条绑定。
  - **I5**（原始名无标记）：D6 落地。两屏各加一行 muted 说明。
  - **T5 的键位名部分**：`esc`/`Esc`、`shift+tab`/`Shift+Tab` 的分歧随 D22 消失。
    其余部分按用户裁决不认领，仍在 T5 行挂账。
  - **计划内但未消除**：无。
- 建立的不变量：
  - **不变量 13「提示与绑定一致」**：由
    `test_key_placeholders_are_bound_on_the_surface_that_shows_them` 守住——扫
    目录里属于 `KEY_NAMES` 的占位符，按 key 前缀路由到对应控件，断言
    `KEY_BINDINGS` 里的按键序列在那个控件**真实的** `KeyBindings` 里注册过。
    期望值不抄一份源码里的绑定表，直接从 `build_*` 造出来的 app 上读——抄一份
    就又是第二处「哪个键做什么」的声明，正是本条要防的事。归一化借
    prompt_toolkit 自己的 `KeyBindings.add`（`"c-j"` → `Keys.ControlJ`），不复制
    库的映射规则。
  - **不变量 13 的棘轮**：`test_no_raw_key_spellings_in_the_catalog` 断言目录里
    不再出现裸键位写法。扫描前先摘掉占位符——`{esc}` 里的 `esc` 是**引用**，
    正是本守卫要求的写法。判据按「哪些串在英文里不可能是普通词」分两档：修饰键
    前缀与箭头字形任何大小写都算，`Enter`/`Space`/`Tab` 只认首字母大写的整词
    （小写的 "enter plan mode" 是动词，正当地住在目录里）。
  - **不变量 9「导航语义共享」**：边界条款写进不变量正文（无文本缓冲才上字母键
    与数字键；数字在面板上只落到选中）。行为本身由三个控件测试文件里的 15 条
    新用例守住，不变量正文的边界本身仍靠人工评审，登记遗留风险。
  - **既有守卫的覆盖面补口**：`_accessor_key_arguments` 现在同时认
    `messages.text` 与 `messages.hint`——漏掉后者会让键位提示那一族条目同时逃过
    「key 在目录里」与「目录里没有孤儿」两条守卫。
  - **`/help` 左列的校验**（复审补）：`test_help_key_rows_are_bound_on_the_input_app`
    把 `banner._KEY_ROWS` 的每个键位名按输入框的真实绑定校验。那一列不经目录
    （键位写法是标识符），上一条守卫看不到它——而它正是 D23 声称的「全表」。
    配套两条：`test_shared_navigation_keys_are_discoverable_in_help` 把共享导航
    约定的两条钉成必须在 `/help` 在场，
    `test_shared_navigation_keys_are_bound_on_every_list_control` 把它们按三个
    控件各校验一遍。分开写是因为失败含义不同——一条是「用户查不到」，另一条是
    「查到了但按下去没反应」。
  - 六条守卫逐条做了红测（让 `controls.select.hint.mode` 广告一个 select 从不
    绑的 `{ctrl_l}`、把 `live.panel.keys.close` 改回裸 `esc close`、把一处
    `messages.hint` 的 key 写错、给 `/help` 的行表塞一个输入框没绑的键、删掉
    `vim` 行、删掉 select 的 `h` 绑定与把 wizard 的数字循环缩到 3），各自只让
    对应的一条报红；面板那条另用
    `@kb.add("<any>", filter=panel_open, eager=True)` 与「删掉面板的 `j` 绑定」
    两种变异红测，随后全部原样恢复。
- 快照结果：166 场景 / 329 产物中 **7 场景 / 14 产物**有差异，5 个差异族逐条
  对应 3 条决策（多对一）：

  | # | 差异 | 场景 | 决策 |
  |---|---|---|---|
  | 1 | `←/→ page 1/3` → `←→ page 1/3` | `live/select-menu-paged` | D22 |
  | 2 | `esc close` → `Esc close` | `live/toolbar-chips-panel-hint` | D22 |
  | 3 | banner 五条提示转 Title case；`esc/ctrl+c` 的紧凑 `/` 换成与 `/help` 同一个「任选其一」连接符（`Esc / Ctrl+C`） | `screens/banner` | D22 |
  | 4 | banner 增 `Alt+V / Ctrl+V paste`、`Esc Esc rollback` | `screens/banner` | D23 |
  | 5 | `/help` 删 `Alt+V / Ctrl+V` 行、`/rollback` 左列去 `Esc Esc`、approval 描述去 `(shift+tab)`、新增 15 行的 `keys` 分节（含复审补上的 `h j k l` / `1-9` 两行与改写后的 `Ctrl+C` 行） | `screens/help` | D23 |
  | 6 | 两屏新增 raw-name 说明行 | `screens/{messages,messages-single-item,tools-listing}` | D6 |

  无法对应到决策的差异：无。**D7 与 I1 的导航改动在快照里零差异**——它们改的
  是按键行为不是画面，由 15 条新用例覆盖（select 4、wizard 6、面板 5）。
  未变的相邻场景是对照证据：`live/select-menu-approval`（无分页、无
  `on_cycle_approval_mode`，提示本就 Title case）与四个 wizard 场景（中文条目的
  键位名本就是 `Esc` / `Enter` / `←→` / `↑↓`，改成占位符后逐字节不变）。
- 文件规模：本阶段最大产出 `austere/tui/keys.py` 109 行。`austere/tui/` 由 71
  文件 12923 行变为 72 文件 13212 行（+289，主要是 `banner.py` 的两张行表与
  各处的裁决注释）。超过 800 行阈值的仍只有 `adapter.py`（1014，本阶段零改动）。
  第二大 `controls/input_app.py` 635（+3，全是注释）。没有已拆分文件重新长回
  阈值以上。
- 测试变更：
  - `test_prompt_select_app.py`：3 处 `←/→` 断言改 `←→`（D22）；新增 4 条
    （vim 键与方向键共享 handler、首/末项钳位、分页时钳位的边界是**页内**首尾）。
  - `test_status_chips.py`：`"esc close"` → `"Esc close"`（D22）；
    `test_left_and_right_cycle_chips_with_wraparound` 改名为
    `..._move_the_chip_highlight_and_clamp_at_both_ends` 并改断言（D7）——芯片列
    与面板分组读同一份 chips 列表，只钳一边会让同一次 ←/→ 在开面板前后表现不同。
  - `test_prompt_question_wizard.py`：新增 6 条（vim 键是方向键 handler 的
    **子集**——←→ 在内联编辑器里另有一层 `is_editing` 绑定而字母键在那一层
    故意不绑；行钳位；题步钳位；Space 勾选多选；Space 在单选题上不动作也不翻页；
    Space 不打开自定义编辑器）。
  - `test_panel_kill.py`：新增 6 条（vim 键走行与切分组、数字跳行、数字越界被
    忽略、数字撤销已武装的 kill、分组切换两端钳位，以及复审补的「面板绑定压过
    `<any>` 吞噬层」——后者用真实 `KeyProcessor` 喂键，不复刻库的选择规则）。
    两条 async——武装确认要挂 `call_later` 超时，需要运行中的事件循环。
  - `test_tui_structure.py`：`_STYLE_MODULES` 更名 `_TOKEN_MODULES` 并纳入
    `keys.py`（它必须写得出 `Esc Esc`，同 `theme.py` 写得出 `bold underline`）；
    `_ALLOWED_NON_MESSAGE_TEXT` 删 `"Alt+V / Ctrl+V"`（已由 `key_syntax` 拼）、
    `"/rollback [id|--last-turn], Esc Esc"` 改为不含键位的形态；新增五条守卫
    （两条见「建立的不变量」，另三条是复审补的 `/help` 左列校验、共享导航约定的
    可发现性、以及它在三个控件上都真的绑过）。
  - 新增 `tests/tui/test_keys.py`（6 条）：两张表同键、修饰键 Title case + `+`、
    词形键 Title case、箭头是裸字形对、`key()` 未知名字抛 `KeyError`（键位名是
    标识符，与文案缺 key 的降级纪律相反）、`key_syntax` 的拼接。
- 验证：
  - `uv run pytest tests/tui`：803 passed / 3 skipped（基线 776 / 3），collected
    由 779 增至 806。
  - `uv run pytest`：2717 passed / 3 skipped（基线 2690 / 3），collected 由 2693
    增至 2720。+27 逐项对账：`test_keys.py` 6 + 结构守卫 5 + select 4 + wizard 6
    + 面板 6，无其他增减。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过（618 文件
    已格式化）。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零
  改动；无遗留临时脚本、快照产物或调试文件（快照只落在 `/tmp`）。
- 已处理问题：
  - **棘轮把自己要求的写法也判成违规**。`test_no_raw_key_spellings_in_the_catalog`
    首版直接扫模板，`(?i)\besc\b` 当场命中 `{esc}` 里的 `esc`——占位符两侧的
    `{`/`}` 是非词字符，正好构成词边界。改成先 `re.sub(r"\{[^{}]*\}", "", …)`
    摘掉占位符再扫。
  - **`Shift+Tab` 过不了 `str.capitalize()`**。`test_word_keys_are_title_case`
    首版对每个空格分词判 `word == word.capitalize()`，而
    `"Shift+Tab".capitalize()` 是 `"Shift+tab"`。组合键改由上一条按整体形状
    （`(?:Ctrl|Shift|Alt)\+[A-Z][a-z]*`）判，词形那条跳过带 `+` 的词。
  - **wizard 的 vim 键不能断言 handler 相等**。`left`/`right` 在 wizard 上有两层
    绑定（`not_editing` 的换题、`is_editing` 的移动插入光标），字典按键收会只
    留最后一个。改成断言子集：字母键的 handler 集合 ⊆ 方向键的 handler 集合。
  - **面板数字键与 `<any>` 吞噬层的优先级**。担心 `1`-`9` 会被
    `_panel_swallow` 的 `<any>` 吃掉；查 prompt_toolkit 的
    `get_bindings_for_keys` 确认它按 `Keys.Any` 出现次数**降序**排，处理器取
    最后一个匹配——精确绑定天然压过 `<any>`。结论写进 `input_keys.py` 的注释。
    （复审更正：原记录在此写「并由新增的数字用例实测钉住」，属过度声明——
    `tests/helpers/tui_input_app._active` 按 keys 元组**精确相等**筛选候选，
    `<any>` 根本不进候选，那些用例只证明 handler 被调用时做对了事。补救见
    「复审修补」第 2 条。）
- 复审修补（2026-08-15，提交前评审提出四条，全部核实成立并已修）：
  1. **`/help` 键位节没有「列全」**。首版 `_KEY_ROWS` 13 行不含本阶段新增的
     `h j k l` 与面板 `1-9`，而 D23 的裁决文字与 `live/panels.py` 的注释都断言
     它是全表。后果比措辞不符严重：三个控件自己的图例都在跟 context 量表抢列、
     只列最短路径，`/help` 是这两条唯一的可发现处——等于交付了一个用户查不到的
     共享约定。修法：`KEY_NAMES` 增 `vim` / `digits` 两条（`KEY_BINDINGS` 相应
     映射到 `h`/`j`/`k`/`l` 与 `1`–`9`，于是它们同样受守卫校验），`/help` 补两
     行，D23 的「列全」写明口径，`panels.py` 的注释改准。另加
     `test_shared_navigation_keys_are_discoverable_in_help` 把「这两条必须在场」
     钉死。
  2. **面板新绑定与 `<any>` 的优先级无真实覆盖**。新增
     `test_panel_keys_outrank_the_any_swallow_layer`，用
     `get_bindings_for_keys` + filter + **eager 独占** + 取最后一个，复刻
     `KeyProcessor._process` 的裁决。写这条时发现自己对库的第一版理解也是错的：
     原以为 eager 只在「当前键是更长序列的前缀」时才起作用，读源码确认
     `eager_matches` 的筛选是**无条件**的——给吞噬层加 `eager=True` 确实会静默
     吃掉 hjkl/1-9。第一版模型漏了这一步，对 `eager=True` 的变异判绿，补上后
     红测通过。
  3. **`/help` 的 `Ctrl+C` 行比横幅少一层含义**。横幅写 `Esc/Ctrl+C stop`，而
     键位节只写「clear the line; press again to exit」——`input_keys._interrupt`
     在 turn 运行时确实等同 Esc 停止。号称全表的那一节反而比精选的一行漏了一个
     语义。条目改为「stop the turn; on an idle prompt clear the line, press again
     to exit」。
  4. **select 的确认提示只有一半走单点**。`f"1-{digit_count} / {enter}"` 里
     `Enter` 取自 `key()`，但 `" / "` 与数字范围的写法仍在渲染层，与
     `key_syntax(sep=" / ")` 是同一排版约定的两处实现。`keys.py` 增
     `KEY_ALTERNATIVE_SEP` 与 `digit_range(count)`，`key_syntax` 的默认分隔符、
     select 的确认提示、`KEY_NAMES["digits"]` 三处共用（`"1-9"` 就是
     `digit_range(9)`）。
  另有一条**未修**：`/help` 命令节左列的方括号被 rich 当 markup 吃掉。评审确认
  它先于本阶段存在（基线快照里同样缺），本阶段只是把 `Esc Esc` 移出那一列时看见
  它；不修的理由见「遗留风险」。
- 复审修补第二轮（2026-08-15，针对第一轮修补本身的评审，四条全部核实成立）：
  5. **`1-9` 的说明把面板的例外当成了通则**。第一轮写「menus, wizard and task
     panel: jump to the Nth row」，但只有面板是纯跳行：选单的数字键
     `event.app.exit(result=…)` 直接确认退出，wizard 的走 `_activate`（单选题即
     选定并翻页）。不变量 9 的正文恰好反着写。方向是最坏的那个——用户在审批
     菜单里按 `2` 以为只移光标，实际是一次确认（菜单自己的 `1-2 / Enter confirm`
     提示行是唯一兜底）。改为「jump to the Nth row and take it (the task panel
     only moves the selection)」，与不变量 9 的口径一致。
  6. **新守卫只按输入框校验，而那两行点名了三个控件**。
     `test_shared_navigation_keys_are_bound_on_every_list_control` 补上 select 与
     wizard。连带发现探针的一个坑：选单的数字绑定按**当前页行数**封顶
     （`max_digit_count`），2 个选项的探针只绑得出 `1`/`2`，`1-9` 是满档写法，
     所以探针的选项数提到 9——验证的是「机制能绑到 9」，不是「任何菜单恒有 9 行」。
  7. **`KEY_ALTERNATIVE_SEP` 的单点没覆盖横幅**。`keys.py` 自述是「任选其一」
     连接符的唯一来源，但横幅两条仍手写紧凑 `/`，实际渲染是 `Alt+V/Ctrl+V`
     （横幅）与 `Alt+V / Ctrl+V`（/help）两种写法——I2 那一族的残留。改为经
     `keys.hint_tokens()` 注入 `{key_alt_sep}`，两处共用一个常量；横幅因此变宽
     4 列，仍是 100 列下两行。
  8. **`_resolved_handler` 复刻了库的裁决规则**。它自己实现了 prompt_toolkit 的
     「排序 → filter → eager 独占 → 取最后一个」，与同一批测试里
     `_normalized_key_sequence`「归一化借库自己的 API、不复制库规则」的纪律相反：
     库改排序或 eager 语义时，这个守卫会跟着一起判绿。改为用真实的
     `KeyProcessor` 喂键（`set_app` 提供 app 上下文）并按**可观察状态**断言，副本
     消失。红测三种变异（吞噬层加 `eager=True`、删掉面板的 `j` 绑定、以及第 6 条
     的两种表面缺绑）全部报红。
- 偏差：
  - **未新增快照场景**。计划里写了「补 `/help` 两节屏与两个带 raw-name 说明的
    列表屏」，实施时确认这三个场景（`screens/help`、`screens/messages`、
    `screens/tools-listing`）在阶段 1 的场景集里**本来就有**，改动直接落在它们的
    基线对比上——补一份新场景只会得到同一张图的第二份副本。
  - **`test_key_binding_table_covers_every_key_name` 落在 `test_keys.py` 而不是
    结构守卫里**。它写完后发现是 `keys.py` 自身的一致性（两张表同键），按
    AGENTS.md 的「测试归属于它的主要行为」应与其余键位表用例同住；结构守卫只留
    跨模块的那一条。
  - **面板的数字快选只落到选中，不触发行的主动作**。共享规则是「跳到第 N 行并
    触发该行的主动作」，但任务面板没有行级主动作——`Enter` 是面板级的关闭，
    kill 刻意要两次 `x`。若照字面外推，一个数字键就会离「杀掉一个任务」只差一次
    按键。这条投影已写进不变量 9 的正文，不留作暗规则。
  - **`_cycle_chip` / `_panel_switch_group` 越界时不再 `invalidate`**。改钳位时
    顺手让它们在无位移时提前返回，而不是重画一帧没有变化的画面。行为上不可见，
    记在这里以免被读成漏改。
- 遗留风险：
  - **`/help` 左列的方括号被 rich 当成 markup 吃掉**。`key_value_lines` 走
    `Table.add_row(str)`，rich 对 `str` 做 markup 解析，于是
    `/rollback [id|--last-turn]` 上屏成 `/rollback `、
    `/skill [list | reload | <name> [task]]` 上屏成
    `/skill [list | reload | <name> ]`。**这是本阶段之前就存在的缺陷**（基线
    `/tmp/tui-10-A/screens/help.txt` 里同样缺），本阶段把 `Esc Esc` 从那一列移走
    时才看见。没有顺手修，是因为修它会产生一条对应不到任何已裁决决策的快照差异，
    违反外观变更阶段的验收协议。修法是让 `key_value_lines` 对 key 列走
    `Text(key)` 而不是裸 `str`，但它同时是 `/stats` 与 `/runs` 的字段表，值里带
    方括号的数据同样受影响——范围与措辞该由认领它的阶段一并定。
  - **「绑了没说」没有通用守卫**。新守卫守的是「说了没绑」；I4 本身是反方向，
    而反方向要枚举「哪些绑定值得写进 `/help`」——那是产品判断不是结构事实。
    `/help` 的键位节因此仍是一份**人工维护**的表：新增一个键位绑定不会有任何
    测试提醒你去补它。唯一的例外是共享导航约定那两条（`h j k l` / `1-9`），
    因为它们没有别的可发现处，被
    `test_shared_navigation_keys_are_discoverable_in_help` 钉成必须在场。本阶段
    的首版正是栽在这个缺口上（见「复审修补」第 1 条），所以这条风险不是理论上的。
  - **提示 → 控件的路由是前缀约定**。`_HINT_KEY_SURFACES` 按 key 前缀把条目
    分派给三个控件之一，`approval.*` 归输入框（审批的反馈框走 `ui.read_prompt`，
    也就是常驻输入框本身）。新增一族提示条目若不落在已有前缀下，守卫会报
    「no surface owns it」而不是静默放行——这是有意的；但**改错前缀归属**
    （把 wizard 的条目起名成 `controls.select.*`）静态判不出来。
  - **`keys.py` 整模块豁免棘轮**。同 `theme.py` / `controls/style.py`：往里面塞
    一句内联文案不会被 `test_no_prose_literals_in_the_render_layer` 抓住。
  - **空 `/messages` 也会打那行 raw-name 说明**。它是**屏的**约定声明，不是逐条
    注解，所以无条件打——0 条历史时读起来确实像多余的一行。没有加「有内容才说」
    的条件：那个条件其实是个近似（一屏里可能一条 tool 行都没有），做到精确又要
    让说明随内容出现和消失。登记为观察，改不改由后续阶段按整体口径定。
  - **banner 在窄终端折行更早**。提示由 7 条变 9 条，100 列下 2 行、80 列下 3
    行。D23 接受了这个代价（全表在 `/help`），但若将来还要往横幅上加东西，得
    先决定它到底是「一行提示」还是「一段提示」。
  - **wizard 的 `Space` 语义变了但文案没变**。多选题的图例仍是
    `Space/Enter 勾选`（准确：那一行上 Enter 也切换勾选），单选题的图例本就只提
    Enter，所以文案零改动。但**旧习惯是单选题按空格即选定**，这次静默取消——
    没有过渡提示。代码注释与 wizard 自己的 docstring（它一直写着「Space toggles
    a multi-select option」，实现却是 Enter 的别名）现在终于一致。
- 下一阶段：阶段 11（wizard 输入能力对齐与文案归属，外观变更），依赖 D5 的
  已裁决结果（中文条目逐字节先入默认目录，本阶段归位到 `zh-CN` 并给 `en` 补
  英文，T6 随之关闭）与 I3（编辑器缺 Home/End、词移动、剪贴板；含换行的粘贴被
  `isprintable()` 静默丢弃）。本阶段给它留下的直接好处：wizard 的键位名已经是
  占位符，翻译时不必再碰键位；`controls.wizard.hint.*` 的条目边界也已经按「一个
  片段一条」切好。要一并处理的两处 9C 挂账仍在：`tools/renderers/interaction.py`
  的 `"："` 与 `controls/wizard.py` 的 `"；"`（随语言变的全角标点，不同于
  `LABEL_SEP`），以及 wizard 的选择标记字形 `☑ ☐ ◉ ○ ▌ ⚠` 未进 `GLYPHS`。

### 阶段 11A：wizard 编辑器能力补齐与字形 token 化（I3）

- 日期：2026-08-15。
- 状态：已完成。
- 类别：纯重构（含零快照差异的行为扩展）。
- 范围：把 wizard 的自制内联编辑器换成 `Document` 建模的文本对象并补齐主输入框
  白拿的那张编辑表（Home/End、词移动、词删除、行删除、Delete、终端粘贴、系统
  剪贴板），粘贴不再静默丢弃或静默改写；`☑ ☐ ◉ ▌ ⚠` 五个字形进 `GLYPHS`；非 tty
  回退路径接受全角逗号。**明确不做**（相邻但刻意未碰）：
  - 全部文案与标点的值改变（T6、D5、D24、D25 → 11B），包括本阶段新增的两条提示
    条目虽是英文、但 `controls.wizard.*` 其余仍是中文；
  - 编辑态图例补 `paste` 一格（那是可见输出，归 11B）；
  - 改真 `Buffer` + `BufferControl`（D26 已裁决不改，理由记在决策表）；
  - 自定义答案支持多行、历史、补全、撤销、选区；
  - `core` / `app` / `api` 一切。
- 执行基线：提交 `1b9b88f9`，分支 `feat/sub_agent`，开始时工作区干净。
  `austere/tui/` 72 文件 13212 行，其中 `controls/wizard.py` 556。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-11-A` → **168 场景 /
  331 产物**（补场景前是 166/329，见下）。pytest collected：`tests/tui` 806、
  全仓 2720。
- 依赖决策：D26（2026-08-15，Document 建模 + 显式绑定；多行粘贴折成空格 + 提示），
  于本阶段计划期由用户裁决。D24、D25 同期裁决但落在 11B。开始前无未裁决项。
- 修改文件：
  - 新增：`austere/tui/controls/inline_editor.py`（107 行）、
    `tests/tui/test_inline_editor.py`（17 项）。
  - 修改（源码 4 个）：`controls/wizard.py`（556 → 672）、`controls/__init__.py`
    （docstring 补一行，见「偏差」）、`theme.py`（GLYPHS +5）、
    `messages/en/catalog.py`（+2 条、`unanswered` 的 `⚠` 改占位符）。
  - 修改（测试 2 个）：`tests/tui/test_prompt_question_wizard.py`（新增 9 项）、
    `tests/helpers/tui_snapshot/scenarios/live.py`（新增 2 场景 + 驱动辅助）。
  - 删除 / 移动：无。
- 消除的问题条目：
  - **I3 的能力半边**：编辑器由 6 条绑定变为 20 条，覆盖 Home/End（含 `Ctrl+A/E`）、
    词移动（`Alt+B/F`、`Ctrl+←→`）、词删除（`Alt+Backspace` 按字母数字分词、
    `Ctrl+W` 按空白分词，两档之分沿用 readline 的
    `backward-kill-word`/`unix-word-rubout`）、行删除（`Ctrl+K`/`Ctrl+U`）、
    `Delete`、终端括号粘贴、系统剪贴板（`Ctrl+V`/`Alt+V`）。
  - **I3 的静默半边**：含换行的粘贴过去被 `event.data.isprintable()` **整段**求值
    丢弃且无反馈。现在换行与制表折成空格（内容不丢、单行布局不破），改写过就在
    图例行位置报一行提示，下一次按键即清（同 `st["warn"]` 的既有生命周期）。
    丢弃字符与折成空格**分开报**：前者内容没了、后者内容还在，用同一句话说会把
    「删掉了」讲成「折叠了」。剪贴板为空、或装的是图片/文件时同样报一行，而不是
    按一次 Ctrl+V 什么都不发生。
  - **在途剪贴板的会话守卫**：`read_clipboard` 是 shell 出去读的（子进程 5 秒
    超时，WSL 还要先起 powershell），等待窗口是秒级的。编辑会话带世代号
    （`st["session"]`，提交或放弃时 +1，同主输入框的 `_buffer_epoch`），按键那一
    步就把它取到手，读回来对不上就连内容带提示整个丢弃。
  - **9C 挂账「wizard 字形未进 GLYPHS」**：`☑ ☐ ◉ ▌` 与目录里那个 `⚠` 全部进
    `GLYPHS`。空心单选没有自己的 token——复用既有的 `pending`（`○`），「还没选」
    与「还没开始」是同一族语义，另起一个同字符的名字反而与不变量 8「一符一义」
    相左。`⚠` 改由 `{warning}` 占位符注入（同 `{ellipsis}` 的既有模式），字形因此
    不必在每个 locale 的目录里各抄一遍。
  - **计划内但未消除**：I3 的行**记录**在问题盘点里没有关闭——它与 T6 同属阶段 11，
    盘点表的 I3 行由 11B 一并标注关闭，避免一个条目分两次改同一行。
- 建立的不变量：
  - **不变量 3「单一实现」在词边界上成立**：`InlineEditor` 的每个移动/删除都委托
    `Document`（`find_previous_word_beginning` / `find_next_word_ending` /
    `find_start_of_previous_word(WORD=…)` / `get_*_of_line_position`），与主输入框
    经 `named_commands` 用的是同一批函数。由 `tests/tui/test_inline_editor.py` 的
    17 项守住——用例挑的是**语义分界**（词 vs 空白分词、行首行尾、越界钳位、
    「光标前只剩空白」的兜底），不复刻库的正则。
  - **eager 的边界成文并被测**：`escape` 与 `Keys.Any` 两条**不能** eager，否则
    `escape b` 这类双键序列在第一个键就被独占裁决（`eager_matches` 的筛选是无条件
    的），Alt 组合永远到不了。去掉之后靠库自己的排序活着——精确绑定排在 `Any` 之后、
    处理器取最后一个匹配。三条用例分别钉住「Alt 键到得了编辑器」「Alt+B 不会被当成
    一个字符 b 插进去」「孤立的 Esc 仍会在超时后放弃编辑」，全部走**真实的
    `KeyProcessor`**（同阶段 10 复审修补第 8 条的纪律：不复刻库的选择规则）。
  - **在途异步结果不跨会话**：由三条用例守住（迟到的内容落进另一道题、迟到的
    提示挂在另一屏、同一道题上放弃再重开）。剪贴板用一个 `threading.Event` 卡住，
    所以「读取期间用户按了别的键」这件事在测试里是确定的而不是靠 sleep 赌。
  - 七条变异各做了红测：给 `escape` 放回 eager（3 红）、给 `Keys.Any` 放回 eager
    （3 红）、拆掉 `BracketedPaste` 绑定（1 红）、让 `insert_paste` 不报告改写
    （3 红）、让提示不随下一次按键清掉（1 红）、拆掉会话守卫（3 红）、把世代号
    改回在协程里取（3 红），随后全部原样恢复。
- 快照结果：**零差异**。168 场景 / 331 产物，`diff -r /tmp/tui-11-A /tmp/tui-11-B`
  无输出。新增的两个场景在**动任何源码之前**先补进基线（`live/wizard-editing-grid`
  与 `live/wizard-submit-warn-grid`），所以它们同样是逐字节对比的一部分，而不是
  只有改动后的一份。
- 文件规模：本阶段最大产出 `controls/inline_editor.py` 107 行。`controls/wizard.py`
  556 → 672（+116，20 条绑定与它们的裁决注释），仍低于 800 阈值——编辑器抽出去
  正是为了让它不越线。`austere/tui/` 由 72 文件 13212 行变为 73 文件 13447 行。
  超过阈值的仍只有 `adapter.py`（1014，本阶段零改动）。没有已拆分文件重新长回
  阈值以上。
- 测试变更：
  - 无既有断言被改。20 条新增落在 `test_prompt_question_wizard.py` 末尾的三个新
    分节（编辑器键位、在途剪贴板的会话守卫、非 tty 降级路径），另 21 条在新文件里。
  - 驱动统一走 **app 自己的 `key_processor`**（`_CombinedRegistry`：app 绑定 + 控件
    绑定 + 库的默认表），而不是自建 `KeyProcessor(app.key_bindings)`。本阶段动的
    正是 eager 与匹配顺序，拿一份缺了默认表的注册表去验，验的就不是上线时那张。
  - `tests/helpers/tui_snapshot/scenarios/live.py` 新增 `_wizard_feed`，同一驱动
    方式。其中一处妥协写在注释里——`process_keys` 末尾无条件启动 flush 超时协程而
    快照生成是同步的，故临时把 `app.timeoutlen` 设成 `None`；超时本身的行为由
    `tests/tui` 的用例覆盖。
  - `run_question_wizard_fallback` 此前**全仓零测试引用**（已 grep 确认）。本阶段
    给它补了 5 条：全角与半角逗号等价、空格分隔、无法解析时重问、自定义序号会追问
    一次、`KeyboardInterrupt` 返回 None。
- 验证：
  - `uv run pytest tests/tui`：840 passed / 3 skipped（基线 803 / 3），collected
    由 806 增至 843。+37 逐项对账：`test_inline_editor.py` 21 + wizard 16（编辑器
    键位 6 含剪贴板那条的 3 个 parametrize 分支、会话守卫 3、降级路径 5、粘贴
    分类 2），无其他增减。
  - `uv run pytest`：2755 passed / 3 skipped（基线 2717 / 3）。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过（620 文件已
    格式化）。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零改动；
  无遗留临时脚本、快照产物或调试文件（快照只落在 `/tmp`，变异用的备份只落在
  `/tmp` 且已还原）。
- 已处理问题：
  - **快照场景第一版把 `Keys.Left` 当成了字符串**。`Keys` 是 `str` 的子类，
    `isinstance(item, str)` 先判就会把 `Keys.Left` 拆成 `l`/`e`/`f`/`t` 四个字符
    喂进去——第一次生成的快照里自定义行赫然写着 `roll back firstleftleft`，而
    submit 场景压根没离开第一题（`h` 正好是 vim 的左键）。改成先判 `Keys`。
  - **控制键不能喂字面量字节**。测试里 `KeyPress("\x17")` 不等于 `Keys.ControlW`
    ——把原始字节变成 `Keys` 是 vt100 解析器的活，绕过它就只会撞上 `Keys.Any`
    被当成一个普通字符。同理 `"\x1bb"` 要写成 `Keys.Escape, "b"`。
  - **新用例必须是 async**。`process_keys` 末尾的 `_start_timeout` 要
    `get_running_loop()`，同步用例当场抛 `RuntimeError`。全部改 `@pytest.mark.asyncio`
    并用一个 `asynccontextmanager` 在退出时 `cancel_and_wait_for_background_tasks()`
    收掉挂着的 flush 任务，免得在事件循环关闭时留一堆 pending task 噪声。
  - **编辑行没有行尾空格**。非编辑态的自定义行是 `…{label} `（尾随一个空格），
    编辑态是 `…{before}▌{after}`（没有）。第一版断言照抄了前者的形状，全红。
  - **提交前评审提出六条，全部核实成立并已修**（下列 1–4 是本阶段引入的缺陷）：
    1. **在途剪贴板没有会话守卫**（major）。实测复现：第 1 题按 Ctrl+V 后剪贴板
       卡住、用户按 Enter 提交、到第 2 题重开编辑器输入 `hello`，剪贴板返回时
       渲染成 `hello SECRET-FROM-Q1`——上一题的剪贴板内容接在了另一题的答案后面，
       按 Enter 就会一起提交。主输入框早有对应的 `_buffer_epoch`（`input_app.py`
       的注释明写「插进去会绑到错误的消息」），这里照抄了行为却没照抄守卫。
    2. **迟到的提示挂在非编辑态的画面上不走**（minor）。同一处的另一半：提示是对
       「刚才那一次按键」的回应，而 async 分支在 `open_editor`/`edit`/`close` 之后
       才写入，于是它一路跟到别的题上，与注释里自陈的生命周期矛盾。守卫一并覆盖。
    3. **`insert_paste` 把「丢弃字符」也报成「折成空格」**（minor）。返回值只有
       一个布尔，`"a\x00b"` 与 `"a\nb"` 报同一句话；极端情况下整段都是控制字符、
       什么都没插入，提示仍说折叠了。改成 `PasteResult(collapsed, stripped)` 两栏
       分报，丢弃优先——两者都发生时该说的是那件有损的。
    4. **全角逗号那条新分支没有任何测试**（minor）。见「测试变更」。
    5. **`_NOTICE_KEYS` 的位置解包依赖元组顺序**（nit）。插入或重排一条就会静默
       错位。整条路子取消了：`st["notice"]` 改存**成句结果**而不是 key，三个写入点
       各自 `messages.text("字面量")`，目录守卫因此直接看得见它们，元组和解包一并
       消失。（成句在写入时而不是渲染时解析——目录的纪律禁的是 import 期固化 locale，
       同一次交互内的先后不在此列。）
    6. **测试驱动的不是运行期那张注册表**（nit）。见「测试变更」第二条。
  - **世代号在 open 那端的 +1 是死的**。首版在 `open_editor` 与 `close_editor` 两端
    都递增，红测发现拆掉 open 那端**没有任何用例变红**——`open_editor` 只在非编辑态
    可达，开必然跟在关之后，两端都加只是同一件事记两遍。删掉而不是留一行「今天不起
    作用」的代码，理由写进了 `close_editor` 的注释。
  - **世代号必须在按键那一步取**。首版写成 async 绑定、在协程体第一行读
    `st["session"]`，三条守卫用例当场全红：`create_background_task` 只是把协程排进
    队列，协程体要等下一个事件循环 tick 才开始跑，那时用户可能已经按过 Enter——读到
    的就是新世代，守卫自己把自己判绿。改成同步绑定 + 显式
    `create_background_task`，世代号在按键这一步落袋。这一格也做了红测（改回协程内
    取值 → 3 红）。
- 偏差：
  - **提示条目起名 `controls.wizard.paste.flattened` 而不是计划里的
    `…paste.newlines_collapsed`**，文案相应写成 "line breaks and tabs collapsed
    into spaces"，并在评审后追加了第二条 `…paste.stripped`。原因是实现时确认制表符
    与其他不可打印字符同样会被改写，只说 newlines 会漏掉一半事实——而后者是有损的，
    与折叠不能共用一句话。
  - **`InlineEditor` 不进 `controls/__init__.py` 的再导出**。包外没有消费者，门面
    只承接跨包的 import 路径；为整齐而列全模块会多一条没人走的边。理由写进了那个
    docstring。
  - **`⚠` 的占位符化提前到本阶段**。计划把它算作字形 token 化的一部分（值不变，
    零差异成立），实施时确认这同时是 11B 的前置——目录条目一旦改英文，字形要是
    还焊在句子里，`zh_CN` 那份就得把同一个字符再抄一遍。
- 遗留风险：
  - **编辑态的 Esc 现在慢 100ms**。它是 `escape b` 一族的前缀，处理器要等
    `timeoutlen` 才认它是孤立的一个键。非编辑态的 Esc（取消整个向导）不受影响——
    `_is_prefix_of_longer_match` 会求值 filter，`escape b` 在那时是关的。
  - **新增的编辑键一个都没进图例**。Home/End/词移动/词删除/行删除是通用编辑器
    约定，图例行本来就在跟宽度抢地方。守卫是单向的（「说了没绑」报红、「绑了
    没说」不报），所以这批键与阶段 10 登记的 I4 反方向缺口同源：用户只能靠肌肉
    记忆发现它们。`/help` 的键位节是常驻输入框的表，模态控件不在其中。
  - **无换行的粘贴在缺 `BracketedPaste` 绑定时仍然能工作**。变异红测确认拆掉那条
    绑定只红一条用例——另一条（无换行粘贴保持安静）照样绿，因为它会退回
    `Keys.Any` 并通过 `isprintable()`。这是事实而不是缺陷，但意味着「粘贴走的是
    哪条路」只被换行那一格钉住。
  - **剪贴板里的图片/文件只能得到一句「没有文本」**。主输入框会把它们做成附件
    占位符，wizard 不会——自定义答案是一段自由文本，不是带附件的草稿。若将来
    ask_user_question 要收附件，这条要连同工具协议一起重议。
  - **会话对不上时是彻底静默的**。主输入框在同样情形下会提示
    `controls.input.paste_discarded`（「按 Ctrl+V 重试」），wizard 什么都不说：
    它的提示只有图例行一个位置，而那时用户已经在另一道题上，一句「重新粘贴」
    指向的是错的地方。代价是用户按了 Ctrl+V 却始终没看到内容时，得不到解释。
    要真正解掉需要一个不随题目走的通知位，那超出本阶段的范围。
  - **`InlineEditor` 的光标按码点计**。一个 CJK 字符占 2 个终端列但只算 1 个位置，
    所以 `←` 一次跨 2 列。与旧实现一致、也与 `Document` 一致，但它与
    `layout/text.truncate` 的 cell 计数不是同一把尺子。

### 阶段 11B：wizard 文案归位与 zh-CN 建包（T6、D5）

- 日期：2026-08-15。
- 状态：已完成。
- 类别：外观变更。
- 范围：默认目录里 wizard 那批中文条目改英文，中文归位到新建的
  `austere/tui/messages/zh_CN/`；两处全角标点按 D24 分家（展示侧进目录、模型侧成
  渲染层固定英文常量）；编辑态图例补 `paste` 一格；目录守卫扩展到非默认 locale。
  **明确不做**（相邻但刻意未碰）：
  - locale 来源接线（D12 已裁决为 `setting.json` knob，仍未接线——接了要改
    `app/config.py` 与 `cli.py`，越出「不改 core/app」的边界）；因此 `zh-CN` 目前
    只能由 `locale=` 实参选中，没有用户可达的入口；
  - `austere/core` 与 `austere/app` 的字符串（范围外，见「i18n 的范围边界」）；
  - 词形数据（复数/时态）的中文化——`zh_CN` 刻意不带 `wordforms.py`；
  - T5 的另一半（`DANGEROUS` 全大写、状态词小写、工具标签 PascalCase）。
- 执行基线：提交 `48b8e8e3`，分支 `feat/sub_agent`，开始时工作区干净。
  `austere/tui/` 73 文件 13482 行。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-11b-A` → 168 场景 /
  331 产物。pytest collected：`tests/tui` 843、全仓 2758。
- 依赖决策：D5（2026-08-14，默认 locale = `en`，中文条目由本阶段归位）、
  D24（2026-08-15，模型侧固定英文 / 展示侧进目录）、D25（2026-08-15，`zh-CN` 建包
  + 守卫扩展到非默认 locale）、D22（2026-08-14，`{space}/{enter}` 的紧凑 `/` 换成
  `KEY_ALTERNATIVE_SEP`）。开始前无未裁决项。
- 修改文件：
  - 新增：`austere/tui/messages/zh_CN/__init__.py`（21 行）、
    `austere/tui/messages/zh_CN/catalog.py`（50 行，23 条）。
  - 修改（源码 4 个）：`messages/__init__.py`（`_LOCALES` 加一行）、
    `messages/en/catalog.py`（20 条改英文 + `hint.paste` / `tools.interaction.answer_sep`
    两条新增 + `custom_prefix` 移出）、`controls/wizard.py`（图例补 paste、答案文本
    改固定英文常量）、`tools/renderers/interaction.py`（`：` 改目录条目）。
  - 修改（测试 6 个）：`test_prompt_question_wizard.py`、`test_approval_user_question.py`、
    `test_tool_renderers_interaction.py`、`test_messages.py`、`test_tui_structure.py`、
    `tests/helpers/tui_snapshot/scenarios/tools.py`。
  - 删除 / 移动：无。中文条目是「改值 + 新目录里重建」，不是 git 意义上的移动。
- 消除的问题条目：
  - **T6**（语言混杂）：默认目录的 wizard 一批全部英文，全站因此只剩一种语言。
    三条**双语并写**的条目各自收成一个词——`提交 submit` → `submit`、
    `下一题 next` → `next`、`[{key}]输入你的看法` → `[{key}]your own answer`；
    它们当初写成双语正是因为屏上要同时给中文读者和英文关键字，语言统一后这个理由
    消失。两处全角标点按 D24 分家（见下）。
  - **D5 的后半**：中文条目逐条进 `messages/zh_CN/catalog.py`，键与默认目录同名
    同义，占位符逐个对齐。
  - **9C 挂账「CJK 标点仍在渲染层」**：两处都不在渲染层了，但**去向不同**——
    `tools/renderers/interaction.py` 的 `：` 是屏上排版，成为
    `tools.interaction.answer_sep` 条目（`en` 是 `": "`、`zh-CN` 是 `"："`）；
    `controls/wizard.py` 的 `；` 与 `自定义：` 拼进工具结果喂模型并被持久化，按
    D24 成为模块级固定英文常量 `_ANSWER_JOIN` / `_CUSTOM_PREFIX`，切到 `zh-CN`
    也不变。同一条挂账拆成两半是本阶段计划期才看清的：原记录把它们当同一族。
  - **I2 的一处残留**：`controls.wizard.hint.toggle` 里的紧凑 `/` 换成
    `{key_alt_sep}`。阶段 10 复审修补第 7 条把横幅收进了 `KEY_ALTERNATIVE_SEP`，
    漏了这一条，因此这条差异对应 **D22** 而不是 T6。
  - **计划内但未消除**：无。
- 建立的不变量：
  - **非默认 locale 也受守卫**（D25）。此前所有目录守卫都只读 `en`，一份新 locale
    是完全没有守卫的。四条覆盖：`test_translations_only_use_keys_the_default_catalog_defines`
    （翻译里多出来的键永远不会被渲染——渲染层持有的是默认目录那份 key，它不报错，
    只是一条谁也看不见的条目）、`test_translations_carry_the_same_placeholders_as_the_default_entry`
    （占位符是契约：多写一个屏幕上就多一个可见的 `{name}`，少写一个是静默丢信息）、
    以及既有的 `test_every_catalog_template_renders` 与
    `test_no_raw_key_spellings_in_the_catalog` 各自扩到全部已注册 locale。
    占位符的提取借 `string.Formatter().parse`——`text()` 走的就是 `format_map`，
    用同一个解析器才不会与它分叉（复审修补：初版是手写正则
    `\{([a-z_]\w*)…\}`，有两处盲区——转义的 `{{literal}}` 会被当成占位符 `literal`
    而误报，大写开头的名字则整个看不见而漏报）。
  - 四条逐一做了红测（给 `zh_CN` 加一个默认目录没有的键、漏掉 `{warning}`、把
    `{esc}` 就地展开成 `Esc`、写一个未转义的 `{`），各自只让对应的一条报红——
    第三条同时让占位符那条报红，因为展开占位符本身就是少了一个占位符。随后全部
    原样恢复。
  - **不变量 10「文案外置」在两个 locale 上都成立**：`zh-CN` 的存在把「目录可替换」
    从设计意图变成了可执行的事实。实测确认（脚本，非自动化）：`zh-CN` 下已翻的键
    取中文、未翻的键逐 key 回退英文、缺席的整张词形表回退默认 locale 的复数规则、
    `hint()` 的键位注入照常、模型侧字符串不变。
- 快照结果：168 场景 / 331 产物中 **7 场景 / 9 产物**有差异，8 个差异族逐条对应
  4 条决策（多对一）：

  | # | 差异 | 场景 | 决策 |
  |---|---|---|---|
  | 1 | 进度行右端 `提交 submit` → `submit` | `live/wizard-{single,multi,narrow,editing,submit-warn}-grid` | T6 / D5 |
  | 2 | 自定义行 `输入你的看法` → `your own answer`（编辑态连同 `：` → `: `） | 同上 | T6 / D5 |
  | 3 | `多选` → `multi-select`、`下一题 next` → `next` | `live/wizard-multi-grid` | T6 / D5 |
  | 4 | 图例整行转英文（`↑↓ 选项 · Enter 选择并下一题 · ←→ 切题 · Esc 取消` → `↑↓ options · Enter pick and advance · ←→ switch · Esc cancel`） | 五个 wizard 场景 | T6 / D5 |
  | 5 | `Space/Enter 勾选` → `Space / Enter toggle`——分隔符那一半 | `live/wizard-multi-grid` | D22 |
  | 6 | 提交步 `确认提交` → `review and submit`、`⚠ 还有第 2 题未作答 · ←→ 去补全` → `⚠ question 2 is still unanswered · ←→ go fill it in` | `live/wizard-submit-warn-grid` | T6 / D5 |
  | 7 | 编辑态图例增 `Alt+V / Ctrl+V paste` | `live/wizard-editing-grid` | D26（11A 加的能力，本阶段让它可发现） |
  | 8 | 问答块 `问题？：答案` → `问题？: 答案`；多答案 fixture 的 `要；自定义：先备份` → `要; custom: 先备份` | `tools/{tool-ask-user-question,special-ask-question-multi}` | D24 |

  无法对应到决策的差异：无。**`zh-CN` 建包在快照里零差异**——默认 locale 仍是
  `en`，`resolve_locale(None)` 恒返回默认（D12 未接线），所以新 locale 不改变任何
  一帧画面；它由 `test_messages.py` 的用例与四条守卫覆盖。
- 文件规模：本阶段最大产出 `messages/zh_CN/catalog.py` 50 行。`austere/tui/` 由
  73 文件 13482 行变为 75 文件 13575 行（+93）。超过 800 行阈值的仍只有
  `adapter.py`（1014，本阶段零改动）。没有已拆分文件重新长回阈值以上。
- 测试变更：
  - **13 个既有测试因文案改英文而更新**，全是同一类改动：把中文字面量换成对应的
    英文。`test_prompt_question_wizard.py` 8 个（进度行、自定义行、图例、提交步标题、
    未答警告、编辑态标签）、`test_approval_user_question.py` 2 个（答案文本
    `Unit tests；自定义：…` → `Unit tests; custom: …`，验的正是 D24 的模型侧那一半）、
    `test_tool_renderers_interaction.py` 2 个（3 处 `标题：答案` → `标题: 答案`）、
    `test_messages.py` 1 个（`fallback.prompt` 的渲染结果）。断言的语义与覆盖面不变。
  - `tests/helpers/tui_snapshot/scenarios/tools.py` 的 fixture 由
    `- q2: 要；自定义：先备份` 改为 `- q2: 要; custom: 先备份`。它是一份**手写的
    工具结果**，D24 之后 `answer_text` 不再拼出旧那种形状，留着就是一份与实现对不上
    的样本。
  - 新增 2 条 locale 守卫，2 条既有守卫扩了覆盖面（见「建立的不变量」）。
- 验证：
  - `uv run pytest tests/tui`：842 passed / 3 skipped（基线 840 / 3），collected
    由 843 增至 845。
  - `uv run pytest`：2757 passed / 3 skipped（基线 2755 / 3），collected 由 2758
    增至 2760。+2 逐项对账：`test_messages.py` 的两条 locale 守卫，无其他增减。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过（622 文件已
    格式化）。
  - 打包：`uv run python scripts/build_wheel.py` 成功，产物含
    `austere/tui/messages/zh_CN/catalog.cpython-312-darwin.so` 与保持明文的
    `zh_CN/__init__.py`——新子包被 `packages.find` 自动收录，不需要改打包配置；
    随后 `clean_build.py --include-dist` 清理。这一步是特意跑的：9C 的记录里
    `messages/en/` 验过一次，而「加一个 locale 就是加一个包」这个说法只有在打包
    链路上也成立才算数。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零改动；
  无遗留临时脚本、快照产物或调试文件（快照只落在 `/tmp`，变异用的备份已删）。
- 已处理问题：
  - **`；` 与 `：` 不是同一族**。9C 的记录把两处全角标点并列登记为一条挂账，本阶段
    计划期才看清它们分属两个通道：`interaction.py` 的冒号只上屏，`wizard.py` 的分号
    却拼进工具结果喂模型并进历史。合并处理会让工具结果随 UI locale 变——正是 D13
    对审计记录的那条顾虑。D24 因此把一条挂账裁成两半。
  - **提交前评审提出三条，全部核实成立并已修**：
    1. **`zh-CN` 的多选图例指向了一个不存在的行名**（minor，本阶段引入）。
       `hint.next` 译成「next 行进入下一题」，而同一份目录里 `next_row` 是「下一题」
       ——改动前那一行的标签是双语的 `下一题 next`，图例里的 `next` 有对应物；拆开
       之后中文侧再没有叫 `next` 的行，图例却仍让用户去找它。改为「「下一题」行
       前进」并在条目上写明「图例指向的是本目录里那一行的标签」。英文侧无此问题
       （行是 `next`、图例是 `next row advances`）。
    2. **本条记录里的一条遗留风险与实现对不上**（见「遗留风险」的更正说明）。
    3. **占位符守卫的正则有两处盲区**（见「建立的不变量」的复审修补说明）。同处
       函数内的 `import re` 也提到了模块顶部，与本仓其余测试一致。
  - **`_ALLOWED_NON_MESSAGE_TEXT` 没有新增条目**。D24 的裁决文字里写了「进
    `_ALLOWED_NON_MESSAGE_TEXT` 并附理由」，实施时实测确认 `"; "` 与 `"custom: "`
    都过不了棘轮的自然语言判据（`strip()` 后不含空格），根本不会报红。往白名单里
    加两条不报红的条目会让那张表看起来像是它们被守着，实际不是。改为把理由写在
    `wizard.py` 的常量注释里，并在此记录。
- 偏差：
  - **`fallback.custom_prompt` 由 `your view` 改为 `your own answer`**。它原本就是
    英文、不在「20 条中文」之列，本可不动；但它与 `custom_row` 是同一个概念的两个
    表面（tty 与非 tty），两套措辞正是 T6 那一族的问题。zh-CN 侧同样补齐。
  - **`untitled` 在 zh-CN 有译文而 `en` 侧未动**。`answer question` 保持原样，
    `zh-CN` 补 `回答问题`——它本就是英文条目，不属于归位范围，但既然建了 locale，
    漏掉它会让同一屏出现中英混排。
- 遗留风险：
  - **英文图例在窄终端会从词中间断开**。48 列下实测
    `←→ switc` / `h · Esc cancel`——`_wrap_visual_lines` 是**按字符**折行的，
    对 CJK 正确，对英文就会切断单词。这个算法先于本阶段存在，是文案转英文让它显形。
    没有顺手改成按词折行：那会同时作用于题目、why 与选项标签（都可能是 CJK），
    是一条需要自己裁决的新行为，且会产生对应不到已有决策的快照差异。
  - **`zh-CN` 没有用户可达的入口**。D12 已裁决来源是 `~/.austere/setting.json` 的
    运行期 knob 但仍未接线，所以它今天只能由 `locale=` 实参选中。守卫保证它不腐坏，
    但**没有任何测试或快照证明它在真实会话里好用**——第一次接线时要重跑一遍
    wizard 的实际渲染（中文比英文宽，图例与进度行的右对齐都可能撞线）。
  - **中文图例在 80 列下比英文短，英文版没有对应的宽度实测**。快照只覆盖 80 与 48
    两档，100 列是常见终端宽度但 wizard 场景没有这一档。
  - **工具结果的线格式跨包无守卫**。`- {id}: {text}` 由
    `core/tools/implementations/user_question/provider.py` 拼出，由
    `tui/tools/renderers/interaction.py` 的 `_ask_question_answer_rows` 解析，两侧
    分属不同的包、没有共享的常量，也没有测试把它们钉在一起。（复审更正：本条初稿
    写的是「自定义答案里若出现 `: ` 会让解析切错位」，核实**不成立**——解析用的是
    `split(":", 1)`，只取第一个冒号，答案内部有多少冒号都不影响切分。D24 把前缀改成
    含冒号的 `custom: ` 因此不构成新风险。留着那句错的描述会让后续阶段去修一个不
    存在的问题。真正无守卫的是**格式本身**：改任何一侧的分隔写法，另一侧会静默解析
    出错行而不是报错。）
- 下一阶段：阶段 12（结构、命名与文档收尾，设施）。它要更新 AGENTS.md 与
  `doc/v2_architecture.md` 的 TUI 与 i18n 契约，并补齐不变量里仍靠人工评审的部分。
  本阶段留给它的直接输入：不变量 9 的边界条款、不变量 13 的反方向（「绑了没说」）
  与不变量 14 的文件粒度目前都只有人工评审；`zh-CN` 的存在也让「i18n 接口够不够用」
  第一次有了可回答的对象——阶段 12 若要写 i18n 契约，应当以它为样本而不是以 `en`。

### 阶段 12A：补齐不变量的 meta-test

- 日期：2026-08-15。
- 状态：已完成。
- 类别：设施 + 纯重构（两者验收标准相同：快照零差异）。
- 范围：给此前只靠人工评审或一次性 grep 的不变量补静态守卫——不变量 1（颜色与
  字形的 token 单点）、3（块装配单点、时长单点、纯 renderable 包不碰 console/
  display 服务）、8（字形重复值必须逐组登记）、9 的边界条款、14（800 行棘轮 +
  具名豁免）；把不变量 10 的**整模块豁免**换成按类别排除；以及为让「块装配单点」
  写得成绝对断言而做的三处零差异折并。
  **明确不做**（相邻但刻意未碰）：
  - `Padding(…, (0,0,0,2))` 那一族手写缩进（`execution.py` 2 处、`subagent.py`
    2 处、`listings.py` 1 处、`replay.py` 6 处）。阶段 8A 已把它们「观察登记
    （未在本阶段范围）」；它们是块内缩进而不是 head+body 语法，且 `Padding` 与
    `BranchRuled.indent` 的行尾空白行为不同，折并必然改画面；
  - 任何会改画面的缺陷修复（归 12B）；
  - `tests/` 自己的行数守卫。测试布局归 `doc/test_suite_migration.md`，本阶段
    只在本文件上遵守它（见「已处理问题」）。
- 执行基线：提交 `af814c77`，分支 `feat/sub_agent`，开始时工作区干净。
  `austere/tui/` 75 文件 13577 行，超 800 阈值的仅 `adapter.py`（1014）。快照基线
  `uv run python -m tests.helpers.tui_snapshot --out /tmp/tui-12a-A` → 168 场景 /
  331 产物。pytest collected：`tests/tui` 845、全仓 2760。
- 依赖决策：无新增。本阶段兑现的是既有裁决的守卫——D4（字形全 Unicode）、
  D16（时长单一策略）、D18/D19/D20（钳制与块体形态）、D22（键位名单点）。
  开始前无未裁决项。
- 修改文件：
  - 新增：`tests/tui/test_tui_token_sources.py`（242 行，8 条守卫）、
    `tests/helpers/tui_source.py`（123 行，共享 AST 取数）。
  - 修改（源码 7 个）：`blocks/result.py`（+`rule_flush` 形态与 `labeled_block`）、
    `blocks/__init__.py`（门面再导出）、`layout/rules.py`（移出 `labeled_block`）、
    `layout/__init__.py`（去掉再导出）、`stream/dispatch.py` 与
    `stream/tool_events.py`（改 import 源）、`approval.py`（两处改走 `block()`）。
  - 修改（测试 3 个）：`tests/tui/test_tui_structure.py`、`tests/tui/test_panel_kill.py`、
    `tests/tui/test_blocks_result.py`（新形态的逐行断言，评审后补）。
  - 移动：`labeled_block` 由 `austere/tui/layout/rules.py` 到
    `austere/tui/blocks/result.py`；`test_tui_structure.py` 的 6 个 AST 助手到
    `tests/helpers/tui_source.py`（改为公开名）。
- 消除的问题条目：本阶段不消除 C/T/I/S 条目（它们在阶段 2–11 已全部关闭），
  消除的是**遗留风险**：
  - **阶段 4 的「不变量 1 颜色部分只有 grep 人工复核」**：
    `test_no_color_literals_outside_the_token_layer`。实测当前违规 0——24 处 hex
    全在 `theme.PALETTE`，`ansi*` 具名色全仓零处（正则必须带词边界，`transient`
    里藏着一个 `ansi`）。
  - **阶段 8A 的「装配与脚注各只剩一个构造点靠验收 grep 兜底」**（原话：「阶段
    12 的 meta-test 是它的归宿」）：`test_block_grammar_is_built_only_by_the_
    block_constructors`，配合下面的三处折并。
  - **阶段 9 / 9D 的「层级表与实际依赖不符」**：改为
    `test_pure_renderable_packages_do_not_import_the_console_services`，并更正
    那两条记录里的失实描述（见「已处理问题」）。
  - **阶段 10 的「不变量 9 边界条款仅人工评审」**：
    `test_chip_focus_leaves_letters_and_digits_to_the_input_buffer`。
  - **阶段 10 的「`keys.py` / `theme.py` / `controls/style.py` 整模块豁免棘轮」**：
    换成按类别排除，三个 token 模块从此照常被扫。
  - **计划内但未消除**：不变量 13 的反方向（「绑了没说」）、不变量 7 的区域边界、
    不变量 8 的「义」、不变量 14 的「一个关注点」——四条都不是结构事实，理由逐条
    写进 `doc/tui_contract.md`（12C）与本条「遗留风险」。
- 建立的不变量：8 条新守卫，全部为静态 AST 断言，无一靠人工评审。
  - `test_no_color_literals_outside_the_token_layer`（不变量 1 颜色）
  - `test_no_bare_glyph_literals_outside_the_token_layer`（不变量 1 字形 / 8）
  - `test_glyph_table_has_no_unrecorded_duplicate_values`（不变量 8）
  - `test_block_grammar_is_built_only_by_the_block_constructors`（不变量 3）
  - `test_duration_is_formatted_only_by_the_counting_module`（不变量 3）
  - `test_pure_renderable_packages_do_not_import_the_console_services`（不变量 3/4）
  - `test_no_tui_module_exceeds_the_review_threshold`（不变量 14）
  - `test_the_line_budget_exemptions_are_still_needed`（豁免表自身的反向棘轮）
  - 加 `test_chip_focus_leaves_letters_and_digits_to_the_input_buffer`（不变量 9
    边界条款，落在 `test_panel_kill.py` 的共享导航节，按「测试归属于它的主要
    行为」）。
  - 加 `test_rule_flush_form_keeps_the_rail_but_drops_the_blank` 与
    `test_labeled_block_is_the_rule_flush_form_with_a_styled_string_head`
    （新形态的逐行断言，与 branch/rule/bare 三个兄弟同形；评审后补，见
    「已处理问题」）。
  - **豁免全部具名且带理由**，共 4 条：`markdown/wrap.py`（CJK 断行标点集里的
    `…` 是标点不是省略号标记）、`screens/banner.py`（`left_ruled` 套整个横幅，
    没有头行，不是 head+body 语法的实例）、`tools/renderers/execution.py`
    （`timeout={n}s` 是超时**参数**不是已耗时长，走 `format_duration` 会把 120
    变成 `2m 0s`）、`adapter.py`（行数上限 1014）。
  - **10 条红测逐一做过**：塞一个 hex 字面量、手打一个 `⎿`、给 GLYPHS 加一个
    重复值、在 `screens/` 手写 `left_ruled` import、在 `stream/turn.py` 写
    `f"took {n}ms"`、让 `blocks/lang.py` import `display`、让 `adapter.py` 多
    一行、在 `theme.py` 写一句英文、把豁免上限抬到 2000、去掉输入框 `j` 绑定的
    `panel_open` 过滤。各自只让对应那一条报红，随后原样恢复。**一处例外**：
    `f"took {n}ms"` 同时让 prose 守卫报红（两个字母词 + 空格），这是两条守卫
    覆盖面重叠而不是误报。拆文件之后又完整重跑了一遍。
- 快照结果：**零差异**。`diff -r /tmp/tui-12a-A /tmp/tui-12a-B`，168 场景 /
  331 产物，无输出。三处折并各自单独跑过一次对账。
- 文件规模：`austere/tui/` 由 75 文件 13577 行变为 75 文件 13593 行（+16，
  `blocks/result.py` 的第四种形态与文档注释）。超 800 阈值的仍只有
  `adapter.py`（1014，本阶段零改动），现在由新守卫具名豁免钉住。
  测试侧：`test_tui_structure.py` 一度涨到 961 行（超 AGENTS.md 的 ~800 行测试
  阈值），已拆为 641 + 242 + 123，见「已处理问题」。
- 测试变更：
  - 无既有断言因外观变更而更新——本阶段快照零差异，没有任何测试需要改。
  - `test_tui_structure.py` 的三处**非新增**改动：docstring 按新分工重写；
    `_ALLOWED_NON_MESSAGE_TEXT` 增 `"Esc Esc"`（键位写法，理由挂在既有的
    「/help 左列」那条注释下）；`_TOKEN_MODULES` 整模块豁免删除，换成
    `_looks_like_style_attributes` 类别排除。
  - 新增 11 条用例（8 条结构守卫 + 1 条导航边界 + 2 条新块形态断言），
    collected 由 845 增至 856。
- 验证：
  - `uv run pytest tests/tui`：853 passed / 3 skipped（基线 842 / 3），collected
    由 845 增至 856。
  - `uv run pytest`：2768 passed / 3 skipped（基线 2757 / 3），collected 由 2760
    增至 2771。+11 逐项对账：8 条结构守卫 + 1 条导航边界 + 2 条块形态断言，
    无其他增减。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过。
  - 打包：`uv run python scripts/build_wheel.py` 成功（`labeled_block` 换包会
    影响 Cython 编译单元的构成，所以特意跑了一次），随后
    `clean_build.py --include-dist` 清理。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零改动；
  无遗留临时脚本、快照产物或调试文件（快照与探针备份只落在 `/tmp`，已删）。
- 已处理问题：
  - **`labeled_block` 与 `block(form="rule")` 只差一个空行，不能合并**。原以为
    可以直接折进 `rule`，实测那会给三处事件流通知块（node failed / policy denied /
    崩溃后未知调用）各加一个空行——改画面。改为在 `BlockForm` 上加第四种形态
    `rule_flush`（两条轴：挂什么连接符 × 头行后隔不隔空行），`labeled_block`
    保留名字但住进 `blocks/result.py` 并由 `block()` 实现。
  - **`Group(top_rule, Group(head, Text(""), body))` 与
    `Group(top_rule, head, Text(""), body)` 逐字节等价**。`approval.py` 的第二处
    折并要把三个元素包进一层 `Group`，事前不确定嵌套是否影响测宽（面板是「值」，
    要被测宽、capture 成 pt 头、打 scrollback、决策后重打）。11 个 approval 场景
    的快照对账确认等价。
  - **测试文件自己撞了 ~800 行阈值**。新守卫写完后 `test_tui_structure.py`
    是 961 行——在同一次改动里加行数棘轮却让测试文件超阈值，说不过去。按
    「一个文件一个被读取的理由」拆成两个：`test_tui_structure.py` 守**模块之间**
    的关系（依赖方向、状态归属、文案与键位同源），`test_tui_token_sources.py` 守
    **一个概念一个定义点**。6 个 AST 助手因此有了第二个消费者，按
    `doc/test_suite_migration.md` 的共享助手政策搬进 `tests/helpers/tui_source.py`
    并改为公开名。拆分后重跑全部红测。
  - **批量改名把四个用例连带删掉了**。拆分时用「按起止标记切段」的脚本删共享
    助手，`_fstring_text` 那一段的终点标记选得太远，连带切掉了
    `test_no_bare_counted_nouns_outside_the_formatter` 等 4 条。用例数从 25 掉到
    21 时发现。改为从 `git show HEAD:` 取原文重新施加改动，并以「用例数 17 + 8」
    对账。另有三处 `_modules()` → `tui_modules()` 的子串误替换
    （`_render_modules()` 里也含 `_modules()`，`test_..._tui_imports` 里也含
    `_imports(`），由 ruff 的 F821 当场抓出。
  - **`ansi` 的词边界**。颜色守卫首版不带 `\b`，`transient` 里的 `ansi` 当场
    假阳性两处（`display.py` / `approval.py`）。
  - **样式属性串里的 `{}`**。类别排除首版按空格切词后要求每个词都是样式属性名，
    但 `fstring_text` 把插值还原成 `{}`，于是 `f"{PALETTE['x']} bold noinherit"`
    过不了。`{}` 里装的是色值 token 不是词，跳过它。
  - **提交前评审提出四条，三条核实成立并已修，一条不成立**：
    1. **新形态 `rule_flush` 没有任何渲染断言**（minor，本阶段引入）。
       `test_blocks_result.py` 对 branch / rule / bare 三种形态都有逐行精确
       断言，唯独新加的第四种没有——而它与 `rule` 的**唯一**区别就是头行后那
       一个空行。实测变异（把 `rule_flush` 分支写成
       `Group(head, Text(""), left_ruled(…))`）：**全仓 pytest 2768 全绿**。
       评审说「没人会发现」这一半需要更正——快照 A/B 对账**会**抓到
       （`transcript/{node-failed,policy-deny,tool-invocation-unknown}` 3 场景 /
       6 份产物）。但那是需要人手动跑的验收步骤，而三个兄弟形态都有单测；把
       区分新形态的那一位单独留给手动步骤是反的。补两条同形断言，红测确认。
    2. **块语法守卫只看导入名，换个 import 形式就能绕过**（nit，成立）。
       `from austere.tui import layout` 与 `import austere.tui.layout` 之后写
       `layout.left_ruled(...)`，`_BLOCK_GRAMMAR_NAMES.intersection(names)`
       恒为空——模块级 `import` 语句本来就没有名字可查
       （`tests/helpers/tui_source.py` 的 `ast.Import` 分支返回空名字列表，
       那是给环检测用的，只需要目标模块名）。两种写法各做了一次变异，守卫都
       判绿。补一条**属性名**检查（`ast.Attribute` 的 `attr` 落在保护名集合里
       就报红），与 import 形式无关，是真正兜底的那条。
    3. **`_looks_like_style_attributes` 的 10 词表会以指向错误的报错失败**
       （nit，成立）。以后在 `theme.py` 写一个 `blink` / `conceal`，或写一个
       带字面色值的样式串，会以「prose literals outside the catalog」报红——
       把人引到文案目录上，而问题在这张表里。改为**从库本身取词表**
       （`rich.style.Style.STYLE_ATTRIBUTES` + prompt_toolkit 的否定式与字体
       族），并让 `#rrggbb` 与 `{}` 一样按「值」跳过。与
       `_normalized_key_sequence`「归一化借库自己的 API」是同一条纪律。
       评审举的具体例子 `"bold #d7875f"` 其实**不会**触发（`d7875f` 里没有
       连续两个字母，凑不够 `_looks_like_prose` 要的两个词），但
       `"bold #eae4d6"` / `"default on #2a2622"` / `"bold blink"` 会——机制成立，
       样本选得不巧。
    4. **`labeled_block` 的 `body: RenderableType | str` 与 `block()` 标注不
       自洽——不成立**。rich 的
       `RenderableType = Union[ConsoleRenderable, RichCast, str]`，`str` 本来就
       是它的成员，所以 `| str` 是**冗余**而不是不一致，传进
       `block(body: RenderableType | None)` 类型上也成立。那个 `| str` 是从
       `layout/rules.py` 的原签名逐字搬过来的（`left_ruled` / `branch_ruled`
       至今仍这么写）。既然它现在住在 `block()` 隔壁，顺手去掉冗余部分与邻居
       对齐，但这不是缺陷修复。
- 偏差：
  - **新增两个文件而不是计划里的「在 `test_tui_structure.py` 上扩展」**。理由是
    行数阈值（见「已处理问题」）。计划写的是单文件扩展，实施时那会造出一个
    961 行的守卫文件。
  - **不变量 9 边界条款的守法与计划不同**。计划写「构造 chip-focused 状态，按
    `j`/`2`，断言字符落进 buffer」，并说复用 `_key_surfaces()` 的探针。实施时
    发现 `test_panel_kill.py` 已有更合适的宿主（「共享导航约定」一节）与
    `_panel_controller` / `_press`，但它的 `_feed` 只装 **app 级**注册表——
    self-insert 来自 buffer 自己的绑定，缺了控件那一层永远看不见。新增一个
    `_type()` 走 `app.key_processor`（完整 `_CombinedRegistry`），并在两个 helper
    的 docstring 里写明各自证的是什么。
  - **计划把「时长单点」的豁免说成「需一个决策」，实际按具名豁免处理**。
    `timeout={n}s` 是超时参数不是已耗时长，两者不是同一个概念，不需要产品裁决，
    只需要在守卫里说清楚。
- 遗留风险：
  - **块装配守卫认名字，不认「装配」本身**。补上属性名检查之后，两条 import
    路都堵住了，但它守的仍是「谁碰得到这几个原语」而不是「谁拼出了 head+body
    的形状」。一个自己 `yield Segment("│ ")` 的渲染体不会被拦。
  - **`Padding` 那一族手写缩进仍在**（8A 登记的观察未变）：`_BRANCH_INDENT = 2`
    是 `blocks/result.py` 的单点，而 9 处 `Padding(…, (0,0,0,2))` 与 2 处
    `(0,0,0,4)` 各自重新写了那个数字。它们不是 head+body 语法，故不在本阶段
    守卫的口径内。
  - **行数豁免表是手工数字**。`adapter.py` 的 1014 写死在测试里，缩了之后要手动
    下调——`test_the_line_budget_exemptions_are_still_needed` 会提醒，但提醒的
    形式是一条失败，不是自动更新。
  - **`tests/` 没有行数守卫**。本阶段自己撞了阈值才发现（见「已处理问题」），
    靠的是人看见 961 这个数字。测试布局归 `doc/test_suite_migration.md`，那份
    台账的阶段 12 已收尾，没有人认领这条。
  - **不变量 10 的两处缺口不变**（9C 登记）：1 词短标签不被守住；动态拼 key 的
    中段传错值静态判不出。本阶段收紧的是第三处（整模块豁免），不是这两处。
  - **`tests/helpers/tui_source.py` 是新的隐式共享面**。今后往里加助手会同时
    作用于两个守卫文件；它只提供取数、不做断言，这条纪律写在它的 docstring 里，
    但没有守卫。
- 下一阶段：阶段 12B（已登记缺陷收尾，外观变更），依赖 D27。它的直接输入已
  就位：本阶段的实测确认 `layout/rules.py` 的 `Text.from_markup(body) if "["
  in body` 在 168 个快照场景与全部 TUI 用例上**零命中**（用一个打印探针跑过），
  所以关掉 console 的 markup 之后可以把它一并删成 `Text(body)`。

### 阶段 12B：rich markup 吞方括号（D27）

- 日期：2026-08-15。
- 状态：已完成。
- 类别：外观变更。
- 范围：关闭 `AustereConsole` 的 rich markup 解析，并删掉
  `layout/rules.py` 里同族的 `Text.from_markup(body) if "[" in body` 启发式。
  **明确不做**（相邻但刻意未碰）：
  - **英文图例在窄终端从词中间断开**（11B 遗留）。`_wrap_visual_lines` 按字符
    折行，对 CJK 正确、对英文切词。改成按词折行会同时作用于题目 / why / 选项
    标签（都可能是 CJK），是一条需要自己裁决的**新行为**，不是「已登记的小缺陷」；
  - **空 `/messages` 也打 raw-name 说明**（阶段 10 登记为观察，明说「改不改由
    后续阶段按整体口径定」）——它是屏级约定声明，不是缺陷；
  - **`/help` 左列变宽后两行描述折行**（见「快照结果」）。缩短
    `/skill [list | reload | <name> [task]]` 是文案改动，要自己的裁决。
- 执行基线：12A 完成后的工作树（源码 7 个文件已改、快照与 12A 的产出一致）。
  快照基线取 12A 的验收产物（168 场景 / 331 产物）。pytest collected：
  `tests/tui` 856、全仓 2771。
- 依赖决策：D27（2026-08-15，关闭 markup）。开始前无未裁决项。
- 修改文件：
  - 修改（源码 2 个）：`console.py`（`create_console` 增
    `kwargs.setdefault("markup", False)` 与理由注释）、`layout/rules.py`
    （两处 `Text.from_markup(...)` 改 `Text(body)`，模块 docstring 补一段）。
  - 修改（测试 1 个）：`tests/tui/test_console.py` 增 2 条回归用例。
  - 新增 / 删除 / 移动：无。
- 消除的问题条目：
  - **阶段 10 登记的「`/help` 左列的方括号被 rich 当成 markup 吃掉」**。它先于
    阶段 10 存在（那一阶段的基线快照里同样缺），当时不修是因为会产生对应不到
    任何已裁决决策的快照差异——本阶段先补了 D27，条件因此成立。
  - **同一族的另外两半也一并消除**：阶段 10 记录只看见 `/help` 左列，实际
    `key_value_lines` 同时是 `/stats` 与 `/runs` 的字段表、以及工具参数表，
    值里带方括号的数据受同样影响；`layout/rules.py` 的 `if "[" in body` 启发式
    则是第二个入口（body 里出现一个字面 `[` 就被当标记解析）。console 单点关闭
    一次性覆盖三处。
  - **计划内但未消除**：无。
- 建立的不变量：**渲染层打出去的裸 `str` 一律按字面输出**。由
  `test_console.py` 的两条用例守住：
  `test_recording_console_prints_brackets_instead_of_reading_them_as_markup`
  （console 直接 print）与 `test_key_value_lines_keeps_brackets_in_both_columns`
  （表格原语的 key 与 value 两列）。红测：把 `markup` 改回 `True`，两条同时报红，
  其余 10 条不动；随后恢复。
- 快照结果：168 场景 / 331 产物中 **1 场景 / 2 产物**有差异
  （`screens/help.txt` 与 `screens/help.ansi`），2 个差异族全部对应 **D27**
  （多对一）：

  | # | 差异 | 场景 | 决策 |
  |---|---|---|---|
  | 1 | 三处被吃掉的方括号复原：`/skill [list \| reload \| <name> ]` → `…<name> [task]]`、`/rollback ` → `/rollback [id\|--last-turn]`、`/resume ` → `/resume [id\|latest]` | `screens/help` | D27 |
  | 2 | key 列因此由 33 列变 38 列，value 列相应变窄，`/compact` 与 `@planner` 两行的描述在 100 列下折成两行 | `screens/help` | D27（第 1 条的直接后果，非独立改动） |

  无法对应到决策的差异：无。差异条目 2 ↔ 决策条目 1。
- 文件规模：`austere/tui/` 75 文件 13593 行，无变化（`console.py` +10 注释、
  `layout/rules.py` −2）。超 800 阈值的仍只有 `adapter.py`（1014）。
- 测试变更：
  - **零个既有测试需要更新**。没有任何用例断言过被吃掉的输出——这本身说明
    缺陷此前完全靠人眼，是它活了这么久的原因。
  - 新增 2 条回归用例（见「建立的不变量」），collected 由 856 增至 858。
- 验证：
  - `uv run pytest tests/tui`：855 passed / 3 skipped（基线 853 / 3），collected
    由 856 增至 858。
  - `uv run pytest`：2770 passed / 3 skipped（基线 2768 / 3），collected 由 2771
    增至 2773。+2 逐项对账：`test_console.py` 两条，无其他增减。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零改动；
  无遗留临时脚本、快照产物或调试文件。
- 已处理问题：
  - **先证明启发式是死的，再删**。`layout/rules.py` 那两行不能靠读代码判断有没有
    `str` 实参进来（`block()` 的 body 是 `RenderableType`，而 rich 的
    `RenderableType` 本身就含 `str`）。做法是给两个分支各加一句打印探针，跑完
    168 个快照场景与全部 TUI 用例：**零命中**。所以改 `Text(body)` 是零差异的
    清理，而不是一次赌博。探针随后原样撤掉。
  - **`export_text()` 默认清空录制缓冲**。新用例首版连调两次 `export_text()`
    断言 key 与 value，第二次拿到空串。改为取一次结果存下来再断言两遍。
- 偏差：
  - **`Text.from_markup` 的清理归 12B 而不是 12A**。计划写「若分支已死就并进
    12A（零差异搬迁）」。实测确认它确实是死的，但它与 `markup=False` 是同一条
    裁决的两半，分在两个 commit 里会让 D27 的记录只覆盖一半入口——一个后来的
    读者按台账去找「markup 在哪里关的」会漏掉 `rules.py`。放在一起，代价只是
    12B 的 diff 多两行。
- 遗留风险：
  - **`/help` 在窄终端会折更多行**。key 列宽由最长那条命令写法决定，现在是
    38 列（`/skill [list | reload | <name> [task]]`）。100 列下已有两行描述折行，
    80 列下会更多。要收窄只能改文案，那需要自己的裁决。
  - **`markup=False` 是 `create_console` 的默认值，不是硬约束**。调用方仍可以
    传 `markup=True` 盖掉它。全仓只有三处构造 console（`get_console`、快照
    harness、`tests/tui/conftest.py`），都不传，但没有守卫。
  - **`Text.from_markup` 本身仍是可用的 API**。它不受 console 开关影响，将来
    有人想给某段文本加行内样式时，写它是最顺手的路——而那正是这次删掉的东西
    重新长回来的形状。

### 阶段 12C：结构契约与文档收尾

- 日期：2026-08-15。
- 状态：已完成。
- 类别：设施。
- 范围：给 TUI 的**现状契约**建一个不是台账的常驻去处
  （`doc/tui_contract.md`），并把仓库里描述 TUI 的四份文档校准到实际结构。
  **明确不做**（相邻但刻意未碰）：
  - **不改本文档的目标树**（「分层与依赖方向」那一节）。它是阶段 0 的计划快照，
    与落地的出入已在阶段 2B / 9 / 9B / 9C / 9D / 10 / 11 的记录里逐条勘误；按
    「记录只写已经发生的事实」，改写它等于覆盖历史。改为在该节末尾追加一段
    修订说明，把「现状看哪里」指出去；
  - **`doc/test_suite_migration.md` 里失效的源码路径**
    （`austere/tui/layout.py` / `renderer.py`，6 处）。那是一份日期化的
    append-only 迁移台账，写下时是准确的；
  - **任何源码改动**。本子阶段快照天然零差异，仍跑了一遍确认没有误触。
- 执行基线：12B 完成后的工作树。快照基线取 12B 的验收产物（168 场景 /
  331 产物）。pytest collected：`tests/tui` 858、全仓 2773。
- 依赖决策：无新增。本子阶段落地的是 12A/12B 的结果与用户在计划期的三条裁决
  （允许顺手修已登记缺陷、契约落在新建文档、行数守卫用棘轮 + 具名豁免）。
- 修改文件：
  - 新增：`doc/tui_contract.md`（239 行）。
  - 修改（文档 5 个）：`AGENTS.md`、`doc/v2_architecture.md`、
    `doc/v2_current_structure.md`、`doc/frontend_integration.md`、
    `doc/tui_unification.md`（本文件）。
  - 源码 / 测试：零改动。
- 消除的问题条目：本子阶段消除的是**文档失真**，逐条：
  - **`doc/frontend_integration.md` 的硬失效引用**：边界扫描清单写着
    `adapter` / `events` 与 `screens/` / `tools/` / `blocks/`——`austere/tui/
    events.py` 在 9D 已拆成 `stream/`，文件不存在；清单还漏了 `approval.py` 与
    `stream/` `live/` `controls/` 三个包。改为与
    `tests/integration/test_layer_boundaries.py` 的真实扫描表一致
    （`doc/v2_current_structure.md` 那份本来就是对的，两份文档此前互相矛盾）。
    同处 `## TerminalAdapter` 一节仍把 `adapter.py` 说成单体，一并校准。
  - **`doc/v2_architecture.md` 的不完整边界规则**：只点了 `tui/screens/`，
    补齐为 `adapter.py` + `approval.py` + 六个包。
  - **`doc/v2_current_structure.md` 的 tui 树漏了 `keys.py`**——它是键位名的
    单一来源，且是阶段 10 新增的载荷模块；`messages/` 一行也没提 `zh_CN/`。
  - **AGENTS.md 对 TUI 只有五个词**，`messages/`、locale、`keys.py`、
    `theme.py` 单一 token 源、分层、`blocks/` `live/` 一个字都没有，References
    也没有任何指向 TUI/i18n 契约的入口。
  - **计划内但未消除**：无。
- 建立的不变量：本子阶段不新建守卫，建立的是**归属**——
  - `doc/tui_contract.md` 是现状（分层、token 层、i18n 契约、14 条不变量各由
    哪条 meta-test 守住、快照工作流），本文档是历史与裁决表（D1–D27）。两者的
    分工写在两边的开头。
  - 契约文档逐条列出**只能靠人工评审**的 7 项及其不可自动化的理由（不变量 13
    的反方向是产品判断、不变量 8 的「义」不在代码里、不变量 7 的区域划分、
    不变量 14 的「一个关注点」、不变量 10 的两处缺口、包内依赖方向、属性访问
    不受 import 守卫管）。此前这些散在七八条阶段记录的「遗留风险」里。
  - **这一层没有守卫**：文档与代码的一致性靠人工维护，见「遗留风险」。
- 快照结果：**零差异**（`diff -r` 对 12B 的产物，168 场景 / 331 产物无输出）。
  本子阶段不改源码，跑这一遍是为了证明没有误触。
- 文件规模：`austere/tui/` 75 文件 13593 行，无变化。最大产出
  `doc/tui_contract.md` 239 行。没有已拆分文件重新长回阈值以上。
- 测试变更：无。
- 验证：
  - `uv run pytest tests/tui`：855 passed / 3 skipped，collected 858（与 12B
    一致，本子阶段不动测试）。
  - `uv run pytest`：2770 passed / 3 skipped，collected 2773。
  - `uv run ruff check .` 与 `uv run ruff format --check .`：均通过（624 文件
    已格式化）。
- 边界检查：`git status` 确认 `austere/core`、`austere/app`、`austere/api` 零改动；
  无遗留临时脚本、快照产物或调试文件。
- 已处理问题：
  - **阶段 9 与 9D 的一条遗留风险描述失实**。两处都写着「`screens/`、`blocks/`、
    `tools/`、`stream/`、`live/` 都 import `display`」，据此建议按「服务层」修订
    层级表。12A 实测：`blocks/` 与 `tools/` 对 `display` / `console` **零依赖**，
    `live/` 是 9 个模块里 3 个。所以实际边界比那两条记录写的更强也更有用——不是
    「大家都用服务所以层级表画错了」，而是「纯 renderable 生产者一个都不用」。
    按「记录只陈述已确认的事实」，原记录不删改，更正写在修订说明与本条里。
  - **契约文档应当以 `zh-CN` 为样本**。11B 的「下一阶段」明确留了这条：
    「i18n 接口够不够用第一次有了可回答的对象——阶段 12 若要写 i18n 契约，应当
    以它为样本而不是以 `en`」。落实为契约文档里「`zh-CN` 只翻了一半是**正常
    状态**」那一段，以及 D12 未接线的现状与接线时要复验什么。
- 偏差：
  - **`doc/v2_architecture.md` 不承载 TUI/i18n 全文**。总体阶段表的原文写的是
    「更新 AGENTS.md / v2_architecture.md 的 TUI 与 i18n 契约」，用户在计划期
    裁决改为新建 `doc/tui_contract.md` 并进 References。`v2_architecture.md`
    只在 `## TUI event 策略` 开头加一段指针，避免出现第二份契约。
- 遗留风险：
  - **文档与代码的一致性没有守卫**。`doc/tui_contract.md` 逐条点名了 20 多个
    测试函数；改名或删除其中任何一个，文档会静默过期。同理，它引的行数
    （75 文件 / 13.6k / adapter 1014）与场景数（168 / 331）都是手抄快照。
  - **「哪条不变量由谁守」这张表有两个来源**。契约文档里那张表，与
    `test_tui_structure.py` / `test_tui_token_sources.py` 两个 docstring 里的
    清单，说的是同一件事。今天一致，但它们不共享数据。
  - **`doc/test_suite_migration.md` 的失效源码路径仍在**（6 处指向
    `austere/tui/layout.py` 与 `renderer.py`）。按 append-only 台账的性质不改，
    但一个 agent 去 grep「分层守卫在哪」会先撞上它们。
  - **AGENTS.md 增了两条 bullet**。那份文件自己要求「一个新机制最多一条几行的
    bullet」，本次 TUI 与 i18n 各占一条——两者确实是两个机制（换主题与换语言
    刻意解耦），但这让 Package Boundaries 一节继续变长。

### 阶段记录模板

每个阶段完成后按下列骨架追加一条记录，字段顺序不变。不适用的字段写「不适用」并附一句
理由，不得静默省略——省略与"做了但没记"在事后无法区分。

记录只写已经发生的事实。计划、打算、下阶段设想只允许出现在「下一阶段」字段里。

````markdown
### 阶段 N：<标题>

- 日期：YYYY-MM-DD。
- 状态：已完成 / 受阻。
- 类别：设施 / 纯重构 / 外观变更。
- 范围：本阶段做了什么；以及**明确不做什么**——列出相邻阶段中容易被顺手带入、但本阶段
  刻意未触碰的部分。
- 执行基线：提交 `<sha>`，分支 `<branch>`，开始时工作区状态；本阶段涉及的源文件与行数；
  快照基线的生成命令与场景数；`tests/tui` 与全仓的 pytest items 数。
- 依赖决策：本阶段依赖的待裁决条目编号、裁决结果与裁决日期。有未裁决项则本阶段不得开始。
- 修改文件：按新增 / 删除 / 移动 / 修改分类列出；移动类注明源路径与目标路径。
- 消除的问题条目：逐条列出编号（C/T/I/S）与消除方式。计划内但本阶段未能消除的必须单列
  并说明原因与去向。
- 建立的不变量：编号，以及每条现在由什么守住——meta-test、结构检查，还是仅靠人工评审。
  仅靠评审的必须在「遗留风险」中登记。
- 快照结果：
  - 设施 / 纯重构：零差异。注明比对的场景数与比对方式。
  - 外观变更：逐条列出差异，每条对应一项已裁决决策的编号。无法对应到决策的差异按缺陷
    处理，不得记为"预期内"。
- 文件规模：本阶段产出的最大文件行数；超过 800 行阈值的逐个说明保持内聚而不继续拆分的
  原因；确认没有已拆分文件重新长回阈值以上。
- 测试变更：因外观有意变更而更新的测试逐条说明改了什么、为什么；新增测试说明覆盖哪条
  不变量或哪个问题条目。没有测试变更时明确写"无"。
- 验证：`uv run pytest tests/tui`、`uv run pytest`、`uv run ruff check .`、
  `uv run ruff format --check .` 的实际结果，贴出通过/失败/跳过的数字，不写"通过"二字了事。
- 边界检查：`git diff` 确认无未记录的 core / app 行为变化；确认无遗留临时脚本、快照产物
  或调试文件。
- 已处理问题：实施过程中遇到并解决的问题（环境、工具链、初次判断有误的地方）。这一栏保留
  过程事实，即使问题已经消失也不删。
- 偏差：与批准计划的差异及原因。无偏差时写"无"。
- 遗留风险：本阶段留下的、后续阶段必须知道的事实。
- 下一阶段：下一阶段需要先确定的事项。
````

按类别的附加要求：

- **外观变更**阶段额外记录：差异条目数与决策条目数的对应关系（一对多、多对一都可以，但
  必须显式）。
- **移动类**阶段（2B、9C、9D，以及任何搬移测试文件的阶段）额外记录：facade 再导出后
  既有 import 路径的可用性验证方式；若移动了测试文件，按 `doc/test_suite_migration.md`
  的等价性协议记录归一化后的 node ID 守恒结果。
- **受阻**状态的记录同样按本模板写完整，在「遗留风险」中说明阻塞点与解除条件，不留半条
  记录。

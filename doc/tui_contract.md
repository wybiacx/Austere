# TUI 契约

`austere/tui/` 的**现状**：分层与依赖方向、token 层的三个单一来源、i18n 契约，
以及 14 条设计不变量各自由什么守住。

这份文档描述今天的仓库。它的**历史**——每条约束为什么长成这样、哪些方案被否决、
D1–D27 的裁决过程——在 `doc/tui_unification.md`（长期台账，append-only）。两者
分工固定：台账只记已经发生的事，本文档只记当前成立的事。

## 分层与依赖方向

75 个源文件、约 13.6k 行，八个包加七个根文件。依赖严格自上而下，同层之间可以
互相 import 但不得成环。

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
├── stream/               ④ 事件 → 块的编排（12 个模块）
│         ↓
├── live/                 ⑤ live region 渲染（9 个模块）
├── controls/             ⑤ prompt_toolkit 控件（9 个模块）
├── clipboard.py          ⑤ 剪贴板读取
│         ↓
├── approval.py           ⑥ 审批面板、选单分支与决策记录
└── adapter.py            ⑥ TerminalAdapter：协议实现与 turn 生命周期编排
```

### `console.py` 与 `display.py` 是跨层服务，不在编号里

两者是**单例服务**而不是某一层的成员：`get_console()` 是唯一的 Rich Console，
`get_display()` 是流式状态协调器。`screens/`、`stream/`、`live/`、`approval.py`、
`adapter.py` 都直接消费它们——按编号排会把箭头画反，所以它们不参与编号。
（台账在阶段 9 与 9D 各登记过一次「层级表与实际依赖不符」并建议按服务层修订，
这一节就是那次修订。）

真正的边界是另一条，而且更强：

> **`blocks/`、`layout/`、`markdown/`、`messages/`、`tools/` 是纯 renderable
> 生产者——给输入、返回可渲染对象，不自己往终端打，也不问「现在有没有 live
> region」。它们对 `console` / `display` 零依赖。**

由 `test_pure_renderable_packages_do_not_import_the_console_services` 守住。
它保证这些包可以被单测直接调用、被非终端前端复用，也保证块始终是**值**。
（台账阶段 9 / 9D 的遗留风险里写着「`blocks/`、`tools/` 都 import `display`」
——那句失实，阶段 12A 实测更正。）

`controls/` 今天同样零依赖，但它是 prompt_toolkit 那一侧、将来未必，未纳入断言。

### 文件粒度

判据是**一个文件应当只有一个被读取的理由**：改 bash 审批面板的人（或 coding
agent）应该只读那一个文件，而不是把整个 renderer 注册表连同 diff 算法一起载入。
800 行是这条判据的下游指标，不是目的——一个 300 行但混着三个关注点的文件同样要拆。

`test_no_tui_module_exceeds_the_review_threshold` 是这条的棘轮，配一张**具名豁免
表**（`_LINE_BUDGET_EXEMPTIONS`），只许缩不许长；
`test_the_line_budget_exemptions_are_still_needed` 反向守住豁免本身，缩到阈值
以下后那条豁免必须删掉。

当前唯一豁免：`adapter.py`（1014 行）。它是协议门面——`RunEventSink` /
`PromptIO` / `ApprovalUI` 三套协议实现加 turn 生命周期编排；渲染职责已下沉到
`live/` 与 `controls/`，审批分支下沉到 `approval.py`。再长只能拆类。

## token 层：三个平级的单一来源

三者性质相同——渲染期按 key 取值、进程启动即确定、运行期不变——所以平级而不是
从属。分成三个而不是一个，是因为它们各自解析的东西不同，混在一起会让「换主题」
「改键位」「换语言」耦合成一件事。

| 模块 | 拥有什么 | 守卫 |
|---|---|---|
| `theme.py` | `PALETTE`（颜色）、`GLYPHS`（字形/分隔符/省略号）、Rich 主题 | `test_no_color_literals_outside_the_token_layer`、`test_no_bare_glyph_literals_outside_the_token_layer`、`test_glyph_table_has_no_unrecorded_duplicate_values` |
| `keys.py` | `KEY_NAMES`（写法）+ `KEY_BINDINGS`（按键序列）、`KEY_ALTERNATIVE_SEP`、`digit_range()` | `tests/tui/test_keys.py` 全部；目录侧由 `test_no_raw_key_spellings_in_the_catalog` 棘轮 |
| `messages/` | 每个 locale 一个包：`catalog.py` 整句条目 + `wordforms.py` 词形数据 | 见下节 |

`controls/style.py`（prompt_toolkit 样式表）**由 `PALETTE` 派生**，不并列手写；
`test_style_sheets_share_no_conflicting_key_names` 守住两套样式表没有同名不同义
的 key。

键位名的排版约定（D22）：Title case、`+` 连接修饰键、裸箭头对——`Esc` / `Enter` /
`Ctrl+J` / `Shift+Tab` / `Alt+V` / `↑↓` / `←→`。目录条目只写占位符（`{esc}`），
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

这些例外逐条登记在 `tests/tui/test_tui_structure.py` 的
`_ALLOWED_NON_MESSAGE_TEXT` 里，每条带理由。

### locale 的来源：已裁决，未接线

D12 定为 `~/.austere/setting.json` 的运行期 knob（不开 `LANG` 探测、不加 CLI
flag）。**目前没有接线**：`resolve_locale(None)` 恒返回默认 `en`，`zh-CN` 只能
由 `locale=` 实参选中。接线要改 `app/config.py` 与 `cli.py`。

接线时要知道的两件事：`zh-CN` 有守卫保证它不腐坏，但**没有任何测试或快照证明它
在真实会话里好用**（中文比英文宽，wizard 的图例与进度行右对齐都可能撞线）；
千位分隔恒用 `,`，`count_phrase(grouped=True)` 是第一个要回访的点。

## 14 条设计不变量：各由什么守住

「结构」= `tests/tui/test_tui_structure.py` 的静态断言。

| # | 不变量 | 守卫 |
|---|---|---|
| 1 | 单一 token 源 | 结构：`test_no_color_literals_outside_the_token_layer`、`test_no_bare_glyph_literals_outside_the_token_layer`；`test_layout_text.py::test_text_primitives_are_backed_by_the_glyph_tokens`（省略号 / 分隔符派生自 `GLYPHS`）；`test_palette_has_no_ansi_named_colors` |
| 2 | 无同名不同义 | `test_prompt_toolbar_styles.py::test_style_sheets_share_no_conflicting_key_names`（交集限于 `{muted, rule}` 且两侧同源） |
| 3 | 单一实现 | 结构：`test_block_grammar_is_built_only_by_the_block_constructors`、`test_duration_is_formatted_only_by_the_counting_module`、`test_pure_renderable_packages_do_not_import_the_console_services`；导航侧走 handler **同一性**断言（`test_prompt_select_app.py` / `test_prompt_question_wizard.py` 的 `vim_keys_share_the_arrow_handlers`） |
| 4 | 依赖单向无环 | 结构：`test_no_function_level_tui_imports`、`test_module_level_import_graph_is_acyclic` |
| 5 | 无跨模块私有名导入 | 结构：`test_no_cross_package_private_name_imports`（按**目录**判同包） |
| 6 | 状态归属对象 | 结构：`test_event_stream_state_lives_on_the_state_object`（整个 `stream/` 包只许两个模块级持有者） |
| 7 | 字形规则按区域一致 | **部分**。`test_task_panel.py::test_task_panel_glyphs_share_the_turn_marker_vocabulary` 守住 live region 与 transcript 共用词汇；区域边界本身只有文档 |
| 8 | 一符一义 | **部分**。结构：重复值必须逐组登记 + 字形不得手打。语义本身静态判不出 |
| 9 | 导航语义共享 | **部分**。结构：`test_shared_navigation_keys_are_bound_on_every_list_control` / `..._are_discoverable_in_help`；边界条款由 `test_panel_kill.py::test_chip_focus_leaves_letters_and_digits_to_the_input_buffer` 与 `test_arrows_move_the_selection_with_clamping` 覆盖 |
| 10 | 文案外置 | 结构：`test_no_prose_literals_in_the_render_layer`（**部分**，见下） |
| 11 | 形态不硬编码 | 结构：`test_count_phrase_nouns_are_all_in_the_catalog`、`test_no_bracketed_plural_forms`、`test_no_bare_counted_nouns_outside_the_formatter`、`..._in_the_catalog`；加 `test_layout_counting.py` 的两条源表断言 |
| 12 | 拼接不产生新语义 | 结构：`test_message_keys_are_all_in_the_catalog`、`test_no_orphan_message_keys`；`test_messages.py::test_translations_carry_the_same_placeholders_as_the_default_entry` |
| 13 | 提示与绑定一致 | 结构（**单向**）：`test_key_placeholders_are_bound_on_the_surface_that_shows_them`、`test_help_key_rows_are_bound_on_the_input_app`、`test_no_raw_key_spellings_in_the_catalog` |
| 14 | 一个文件一个被读取的理由 | 结构：`test_no_tui_module_exceeds_the_review_threshold` + `test_the_line_budget_exemptions_are_still_needed`（行数那一半） |

### 只能靠人工评审的部分，以及为什么

1. **不变量 13 的反方向（「绑了没说」）。** 守卫守的是「说了没绑」。反方向要
   枚举「哪些绑定值得写进 `/help`」——那是产品判断不是结构事实，`/help` 的键位
   节因此是一份人工维护的表。唯一的例外是共享导航约定那两条（`h j k l` /
   `1-9`），它们没有别的可发现处，被钉成必须在场。
2. **不变量 8 的「义」。** 一个字形承担几个语义，代码里没有这个信息。守卫只能
   守它的必要条件：重复值要登记、字形不许手打。
3. **不变量 7 的区域边界。** 「哪些渲染路径属于同一个区域」是人的划分。
4. **不变量 14 的「一个关注点」那一半。** 行数可以数，关注点不能。
5. **不变量 10 的两处缺口。** `_looks_like_prose` 的判据是「含 CJK，或含空格且
   有 ≥2 个字母词」，所以 1 词短标签（`(empty)`、`new file`）不被守住；动态拼
   key 的族（`_field("graph")` 这类）只锚定前后缀，中段传错值静态判不出。
6. **包内的依赖方向。** 结构守卫按目录放行私有名，所以 `stream/` 12 个模块之间
   互读私有名不会被拦。今天的方向是 `dispatch → tool_events/notifications/turn
   → call_blocks/read_batch/tool_output → commit/state/paths`，无环，加边前要
   自己确认。
7. **属性访问不受守卫管。** `approval.py` 与 `controls/input_keys.py` 都读同目录
   兄弟模块的私有成员（`ui._select_prompt`）；守卫只管 import。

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
  `end_screen` 是屏的唯一进出口。
- **margin 是 `print` 的一等参数**（S6）：`margin=False` 顶格，`marker=` 在首行
  左 gutter 放块头字形。没有逃逸上下文管理器。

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

168 个场景 / 331 份产物，覆盖 transcript 块、slash 屏、审批面板、live region、
markdown 与原语表。`tests/tui/test_snapshot_facility.py` 守住覆盖面守恒：新增一个
事件 handler 或一个 tool renderer 而没有对应场景，会当场报红。

纯重构要求 `diff -r` 零输出；有意的外观变更要能逐条对应到台账里一条已裁决的
决策，对应不上的差异按缺陷处理。

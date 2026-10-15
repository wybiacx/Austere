"""Atelier theme — warm-pigment palette for v2 TUI.

所有颜色集中点。渲染层禁止写裸色，必须从此处的 style key 取。
工具文字与非状态标记使用灰白；tool 蓝只表达进行中状态。
accent 橙只留给横幅品牌与交互状态（排队、输入选区），不染身份标签或帮助条目。
风险与结果由短状态、字形和轨道着色，详细说明使用正文色；内容高亮独立。
"""

from __future__ import annotations

from rich.theme import Theme

PALETTE = {
    "body": "default",
    "muted": "#a8a39a",
    "subtle": "#6a655d",
    "accent": "#e88a6a",
    "tool": "#8aaabe",
    "tool_text": "#bcb8b0",
    "thinking_color": "#a8a39a",
    "success": "#8ab57a",
    "warning": "#dcb870",
    "danger": "#d07060",
    # Approval-mode chips (see controls/style.py toolbar.mode.*): auto_edits
    # takes a cool hue so it never reads as the warm safe/danger anchors.
    "mode_auto_edits": "#6fa89e",  # teal — auto edits, safety-reviewed commands
    "code_bg": "#1c1a18",
    "markdown_strong": "default",
    "inline_code": "#ccccff",
    # Low-key highlight background shared by the echoed user message and the
    # focused background-task chip — one vocabulary, one token.
    "highlight_bg": "#2a2622",
    # diff: 增删行低饱和底色 + 行内变化片段的更亮强调底色。
    "diff_add_bg": "#003806",
    "diff_add_emphasis_bg": "#0a7a17",
    "diff_remove_bg": "#590000",
    "diff_remove_emphasis_bg": "#a81818",
    # Live-region shimmer endpoints (the light sweeping the spinner/tally text):
    # a dim readable base and a soft warm peak.
    "shimmer_base": "#78736a",
    "shimmer_peak": "#eae4d6",
    # prompt_toolkit 控件角色 token。D17 已裁决统一 truecolor（不再随终端
    # 主题浮动）；与 shimmer_peak / warning 同值是刻意的——角色不同、词汇独立，
    # 是否合并按消费面裁量。
    "control_bright": "#eae4d6",
    "control_completion_accent": "#dcb870",
    # control_ghost 曾与 subtle 同值，按 D30 分家：subtle 只承担结构字形（竖条、
    # 分节线、分隔符），3:1 够用；这个 token 唯一的消费点是 auto-suggestion 的
    # **正文**，要按 AA 的 4.5:1 算。保 subtle 的色相与饱和，只提明度——对
    # code_bg 4.55、对纯黑 5.51，且仍明显暗于 muted，ghost < muted < body 的
    # 层次不变。
    "control_ghost": "#888277",
}


# ATELIER_THEME 的覆盖表。单独具名是让「本仓定义了哪些 key」可被程序检查——
# rich Theme(inherit=True) 会把 DEFAULT_STYLES 合并进 `.styles`，从合并表上
# 分不出哪些是我们的覆盖（不变量 2 的守卫测试依赖这份原始表）。
THEME_STYLES = {
    "body": PALETTE["body"],
    "muted": PALETTE["muted"],
    "subtle": PALETTE["subtle"],
    "accent": PALETTE["accent"],
    "tool": PALETTE["tool"],
    "thinking": f"{PALETTE['thinking_color']} italic",
    "success": PALETTE["success"],
    "warning": PALETTE["warning"],
    "danger": PALETTE["danger"],
    "user_input": PALETTE["body"],
    # Echoed user message in the transcript — subtle full-width highlight.
    "user_message": f"on {PALETTE['highlight_bg']}",
    # Arrow on an echoed/replayed user message in the transcript: dim gray
    # (the live input arrow is white; history recedes). Named into the
    # user_message family — the prompt_toolkit sheet owns the bare `prompt`
    # key (the library wraps the live message in class:prompt implicitly).
    "user_message.prompt": PALETTE["subtle"],
    "rule": PALETTE["subtle"],
    "label": f"{PALETTE['muted']}",
    "label.tool": PALETTE["tool_text"],
    "left_rule": PALETTE["subtle"],
    "left_rule.tool": PALETTE["subtle"],
    "left_rule.accent": PALETTE["accent"],
    "left_rule.warning": PALETTE["warning"],
    "left_rule.danger": PALETTE["danger"],
    # diff: 增删行用低饱和背景；行内真正变化的片段再用更亮背景强调。
    "diff.add": f"default on {PALETTE['diff_add_bg']}",
    "diff.add.gutter": f"{PALETTE['muted']} on {PALETTE['diff_add_bg']}",
    "diff.add.emphasis": f"on {PALETTE['diff_add_emphasis_bg']}",
    "diff.remove": f"default on {PALETTE['diff_remove_bg']}",
    "diff.remove.gutter": f"{PALETTE['muted']} on {PALETTE['diff_remove_bg']}",
    "diff.remove.emphasis": f"on {PALETTE['diff_remove_emphasis_bg']}",
    # diff.gap：跳段/省略的 ⋮ 标记（@@ 头在解析期即被丢弃，从不渲染），与
    # 相邻的省略脚注同族灰。
    "diff.gap": PALETTE["muted"],
    "diff.header": "bold",
    "diff.context": "default",
    "tool.name": PALETTE["tool_text"],
    "tool.arg_key": PALETTE["muted"],
    "tool.arg_val": PALETTE["body"],
    "banner.title": f"{PALETTE['body']} bold",
    "banner.meta": PALETTE["muted"],
    # 审批用字重标识待决策区域，色彩留给风险短标签与轨道。
    "approval.head": f"{PALETTE['tool_text']} bold",
    "approval.key": PALETTE["muted"],
    "approval.value": "bold",
    # 标题两级口径（D2 已裁决）：h1 下划线标章级，h2–h6 维持 bold 同貌的
    # 节级——终端样式轴有限，不为深层级引入颜色阶梯。
    "markdown.h1": f"{PALETTE['markdown_strong']} bold underline",
    "markdown.h2": f"{PALETTE['markdown_strong']} bold",
    "markdown.h3": f"{PALETTE['markdown_strong']} bold",
    "markdown.h4": f"{PALETTE['markdown_strong']} bold",
    "markdown.h5": f"{PALETTE['markdown_strong']} bold",
    "markdown.h6": f"{PALETTE['markdown_strong']} bold",
    "markdown.item": "default",
    "markdown.item.bullet": "default",
    "markdown.item.number": "default",
    # 链接可见标记（D3 已裁决）：hyperlinks=True（本仓全部消费点）下 rich
    # 用 link_url 给链接文字着装，link 仅 hyperlinks=False 时消费——两 key
    # 同值只为词汇一致。
    "markdown.link": "underline",
    "markdown.link_url": "underline",
    "markdown.code": f"{PALETTE['inline_code']} not bold",
    # 这条是**防御性覆盖**，不是代码块今天的外观：rich 的默认值是
    # `cyan on black`，而 `markdown/document.py` 的 `CompactCodeBlock` 走
    # `background_color=None`，刻意不消费本条——代码块与正文同底，只靠语法高亮
    # 区分。留着它是为了万一渲染路径回落到 rich 自己的 `CodeBlock`，泄漏出来的
    # 是本仓的暖黑而不是 rich 的 cyan-on-black。「刻意不消费」这件事由
    # `test_markdown.py` 的无背景色断言钉住。
    "markdown.code_block": f"default on {PALETTE['code_bg']}",
    "markdown.block_quote": "default",
    "markdown.hr": "default",
    "markdown.table.border": "default",
    "markdown.table.header": f"{PALETTE['markdown_strong']} bold",
    # *斜体* 不增加样式（CJK 斜体在终端字体下不可靠），只继承外层样式，
    # 不重置前景色。emph 是旧别名。
    "markdown.em": "none",
    "markdown.emph": "none",
    "markdown.strong": f"{PALETTE['markdown_strong']} bold",
    # 钉住其余可达的 rich 默认。kbd 是键位字面量，归行内代码族
    # （不再泄漏 rich 的 bold bright_yellow）；s/paragraph 钉默认值，零外观
    # 变化。rich 默认表里剩下的 markdown.{h1.border,h7,list,text} 是本版本
    # rich 零消费的死默认，不 cargo-cult 覆盖——由 test_markdown.py 的闭合
    # 守卫两层钉住：默认表 key 集合相等抓 rich 升级新增的默认；渲染证据抓
    # h7 类会现形的复活（list 因 item 层 default 钉扎恒无视觉影响）。
    "markdown.kbd": f"{PALETTE['inline_code']} not bold",
    "markdown.s": "strike",
    # paragraph 钉 rich 默认的空样式原值："none" 不发任何 SGR；写 "default"
    # 会给每个段落包一层显式前景重置（SGR 39），字节层面就不再是零变化。
    "markdown.paragraph": "none",
}

ATELIER_THEME = Theme(THEME_STYLES)


GLYPHS = {
    "left_rule": "│",
    "sub_item": "⎿",
    "section_rule": "─",
    # Context gauge on the status row. Heavy/light box-drawing rather than
    # blocks: the two weights join into ONE unbroken line, so the gauge reads
    # as a miniature of the `section_rule` rules bracketing the input box.
    "gauge_filled": "━",
    "gauge_empty": "─",
    "prompt_prefix": "›",
    "menu_cursor": "›",
    "arrow_down": "↓",
    "arrow_up": "↑",
    "response_prefix": "●",
    "label_sep": "·",
    "ellipsis": "…",
    # Live-region spinner 的动画帧（adapter 的执行行自绘轮转）——帧序列的
    # 唯一定义点。
    "spinner_frames": "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏",
    "done": "✓",
    "canceled": "✕",
    # 「进行中」双消费点：turn 尾标（结束时后台工作未竟，非 ✓ 非 ✕）与
    # 任务面板的 in_progress 行（D4 已裁决 live region 全 Unicode，面板并轨
    # transcript 的 turn-marker 词汇）。
    "running": "◐",
    # 任务/步骤未开始（任务面板 pending 行、wizard 提交清单未答项）。
    "pending": "○",
    # wizard 进度点用自己的字形对：当前题实心、其余空心——● 归还
    # transcript 块头单义。
    "wizard_step_current": "◆",
    "wizard_step": "◇",
    # wizard 的选项标记与文本光标（token 化时漏了它们，一直是
    # `controls/wizard.py` 里的内联字面量，后来才补进来）。空心单选没有自己的
    # token——它复用上面的 `pending`，「还没选」与「还没开始」是同一族语义。
    "checkbox_on": "☑",
    "checkbox_off": "☐",
    "radio_on": "◉",
    "caret": "▌",
    # 提示条目以 `{warning}` 占位符引用（同 `{ellipsis}` 的既有模式）：字形是
    # 排版原语不进目录，否则每个 locale 都要抄一遍同一个字符。
    "warning": "⚠",
    # 停靠交互面板的圆角边框（D47），只由 `controls/frame.py` 绘制；transcript
    # 与工具渲染不加框（layout 的「no boxed panels」）。横边沿用 section_rule。
    "frame_top_left": "╭",
    "frame_top_right": "╮",
    "frame_bottom_left": "╰",
    "frame_bottom_right": "╯",
    "frame_side": "│",
}

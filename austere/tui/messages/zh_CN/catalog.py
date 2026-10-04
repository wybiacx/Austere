"""`zh-CN` 的文案条目。

键与默认目录同名同义，值是中文。这一批就是按 D5 先逐字节搬进 `en/catalog.py`、
后来才归位到这里的那些——它们本来就是这个控件唯一的中文，默认目录随之补英文，
全站因此只剩一种语言，中英混排消失。

**不在这里的**同样是裁决：
- `controls.wizard.custom_prefix` 与答案连接符按 D24 根本不进目录——它们拼进工具
  结果喂给模型并被持久化，翻译会让审计记录随 UI locale 变，所以是
  `controls/wizard.py` 里的固定英文常量，切到本 locale 也不变。
- 后来新增的三条粘贴提示与 `hint.paste` 刻意不翻，留给逐 key 回退（理由见
  包 docstring）。
- 词形数据（复数/时态）与 `plural_category` 整体缺席，同样走回退。

占位符必须与默认目录逐个对上：`text()` 走 `format_map`，多写一个占位符就会在屏幕
上留下一个 `{name}`，少写一个则是静默丢信息。键与占位符两项都有守卫
（`tests/tui/test_messages.py`）。
"""

from __future__ import annotations

MESSAGES: dict[str, str] = {
    "tools.subagent.completed": "已完成",
    "tools.subagent.partial": "部分完成",
    "tools.subagent.failed": "失败",
    "tools.subagent.timed_out": "超时",
    "tools.web.fetch.completed": "已完成",
    "tools.web.fetch.partial": "读取不完整",
    "tools.web.fetch.failed": "失败",
    "tools.web.fetch.timed_out": "超时",
    "tools.web.fetch.cache_hit": "网页缓存命中",
    "adapter.model.title": "选择模型",
    "adapter.model.current_context": "当前：{provider} / {model}{sep}推理强度：{reasoning}",
    "adapter.model.target_context": "{provider} / {model}{sep}推理强度：{reasoning}",
    "adapter.model.scope": "仅当前进程生效，不探测或验证远端模型能力。",
    "adapter.model.choice": "{provider} / {alias}{sep}{model}{current}",
    "adapter.model.current": "（当前）",
    "adapter.model.reasoning_title": "选择推理强度",
    "adapter.model.default": "配置默认值（{reasoning}）",
    "adapter.model.default_only": "此模型未声明可调节的推理选项，将保留它的配置参数。",
    "adapter.model.reasoning_disabled": "此模型明确禁用推理控制，设置未改变。",
    "adapter.model.options_disabled": "reasoning_options 为空，配置已关闭可调节的推理选项。",
    "adapter.model.budget_only": "此模型使用 token 预算，请通过自定义 reasoning_options 调整。",
    "adapter.model.protocol_effort": "协议建议未经远端验证，服务端可能拒绝或忽略。",
    "adapter.model.native_effort": "其他原生档位：/effort <值>",
    "adapter.effort.result.rejected": ("远端拒绝了 {model} 的推理参数。当前推理设置：{reasoning}；本地设置尚未撤销。"),
    "adapter.effort.result.parameters_rejected": (
        "远端拒绝了 {model} 的请求参数。当前推理设置：{reasoning}；可检查 effort，但尚不能确定错误由 effort 引起。"
    ),
    "adapter.effort.repair_hint": (
        "可用 /effort <值> 或 /effort default 调整设置，再用 /resume 重试失败节点；未自动降档或重试。"
    ),
    "adapter.effort.repair_blocked": (
        "此次暂停不满足直接改档的安全条件，请先处理已中断轮次，再使用 /effort；未自动降档或重试。"
    ),
    "stream.llm.parameter_rejection": (
        "远端在输出开始后拒绝了请求参数。本轮已结束，推理设置未撤销；可检查 /effort，再发送新消息继续。"
    ),
    "adapter.effort.resume": "当前推理强度：{reasoning}。请用 /resume 重试暂停的请求。",
    "adapter.model.confirm": "确认模型",
    "adapter.model.apply": "应用",
    "adapter.model.vision_unknown": "此模型未明确声明视觉能力，图片支持尚未验证。",
    "adapter.model.result.changed": "模型：{model}{sep}推理强度：{reasoning}（仅当前进程）",
    "adapter.model.result.unchanged": "模型选择未改变：{model}{sep}{reasoning}",
    "adapter.model.result.canceled": "已取消模型选择，设置未改变。",
    "adapter.model.result.unavailable": "当前会话未配置模型切换功能。",
    "adapter.model.result.busy": "对话轮次或模型切换正在进行，请等待完成后再切换。",
    "adapter.model.result.paused": "请先完成或明确处理已中断的轮次，再切换模型；待执行工具未改变。",
    "adapter.model.result.images": (
        "当前上下文含用户图片，但所选模型不支持视觉。设置未改变；如可接受摘要代替图片，可先 /compact 再重试。"
    ),
    "adapter.model.result.context_budget": (
        "有效上下文预算必须大于 40,000 tokens，才能预留压缩空间。"
        "请提高预算、更换模型，或设置 token_budget <= 0 禁用自动压缩。设置未改变。"
    ),
    "adapter.model.result.reasoning_unavailable": "所选模型明确禁用推理控制，设置未改变。",
    "adapter.model.result.config_error": (
        "无法解析模型或推理配置（{error_type}）。请检查参数及凭证是否可用；设置未改变。"
    ),
    "adapter.model.result.prepare_error": "无法准备新模型（{error_type}），仍使用原来的选择。",
    "adapter.model.result.cleanup_warning": (
        "已切换到 {model}{sep}{reasoning}，但旧客户端清理未完成，退出时会再次尝试。"
    ),
    "adapter.model.result.usage": "请直接输入 /model，通过菜单选择模型与推理强度。",
    "screens.help.model": "切换当前进程的模型与推理强度",
    "adapter.effort.result.changed": "{model} 的推理强度：{reasoning}（仅当前进程）",
    "adapter.effort.result.unchanged": "{model} 的推理强度未改变{sep}{reasoning}",
    "adapter.effort.result.canceled": "已取消推理强度调整，设置未改变。",
    "adapter.effort.result.unavailable": "当前会话未配置推理强度调整功能。",
    "adapter.effort.result.busy": "对话轮次或模型切换正在进行，请等待完成后再调整推理强度。",
    "adapter.effort.result.paused": "请先完成或明确处理已中断的轮次，再调整推理强度；待执行工具未改变。",
    "adapter.effort.result.prepare_error": "无法准备推理强度调整（{error_type}），仍使用原来的设置。",
    "adapter.effort.result.cleanup_warning": (
        "{model} 的推理强度已设为 {reasoning}，但旧客户端清理未完成，退出时会再次尝试。"
    ),
    "adapter.effort.result.default_only": "{model} 未声明可调节的推理选项。当前推理强度：{reasoning}；设置未改变。",
    "adapter.effort.result.invalid_option": (
        "{model} 不支持此推理选项。请使用 /effort 或 /effort <选项名>。可用选项：{options}"
    ),
    "screens.help.effort": "调整当前模型的推理强度（仅当前进程）",
    "screens.help.key.newline": "插入换行（自动探测兼容终端；{shift_enter} 需要可区分的按键编码，否则使用 {ctrl_j}）",
    # ── controls / 问答 wizard ─────────────────────────────────────────
    "controls.wizard.confirm_title": "确认提交",
    "controls.wizard.custom_row": "输入你的看法",
    "controls.wizard.custom_row.editing": "输入你的看法：",
    "controls.wizard.fallback.custom_prompt": "输入你的看法",
    "controls.wizard.fallback.prompt": "{index}/{total} {title} {labels} [{key}]输入你的看法",
    "controls.wizard.goto_gap": "{left_right} 去补全",
    "controls.wizard.hint.back": "{left_right} 返回修改",
    "controls.wizard.hint.cancel": "{esc} 取消",
    "controls.wizard.hint.confirm_input": "{enter} 确认输入",
    "controls.wizard.hint.discard": "{esc} 放弃",
    "controls.wizard.hint.move": "{left_right} 移动",
    # 图例指向的是**这份目录里**那一行的标签（下面的 `next_row`），不是英文侧的
    # `next`——原本双语并写的 `下一题 next` 拆开之后，中文侧已经没有叫 `next` 的行。
    "controls.wizard.hint.next": "「下一题」行前进",
    "controls.wizard.hint.options": "{up_down} 选项",
    "controls.wizard.hint.pick_next": "{enter} 选择并下一题",
    "controls.wizard.hint.read_options": "{ctrl_page_up}{key_alt_sep}{ctrl_page_down} 阅读选项",
    "controls.wizard.hint.submit": "{enter} 提交",
    "controls.wizard.hint.switch": "{left_right} 切题",
    # 紧凑的 `/` 换成 `{key_alt_sep}`：「这几个键任选其一」的连接符只有一处来源
    # （D22），中英两份目录都引用它。
    "controls.wizard.hint.toggle": "{space}{key_alt_sep}{enter} 勾选",
    "controls.wizard.multiple": "多选",
    "controls.wizard.next_row": "下一题",
    "controls.wizard.submit": "提交",
    "controls.wizard.unanswered": "{warning} 还有第 {index} 题未作答",
    "controls.wizard.untitled": "回答问题",
    # ── tools / 问答块 ─────────────────────────────────────────────────
    "tools.interaction.answer_sep": "：",
}

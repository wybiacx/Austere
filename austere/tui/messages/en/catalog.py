"""默认 locale（英语）的文案目录：TUI 全部用户可见整句条目。

键按渲染层的模块布局分节（`blocks.*` / `tools.*` / `screens.*` / `stream.*` /
`live.*` / `controls.*` / `layout.*` / `approval.*`），点分小写。菜单项的标签与
说明成对时用 `.label` / `.hint` 后缀，让一条菜单在目录里相邻。

条目**成句**（不变量 12）：占位符是具名的，渲染层只管样式与位置，不再拼片段。
两处例外：分隔符（`LABEL_SEP`）与字形（`GLYPHS`）是排版原语，不进条目；同一
行内 style 不同的相邻片段各自成条，否则样式无处安放。

不进本目录的东西同样是裁决：工具显示名（D13，留 `layout/naming.py`）、键位名
（D22，留 `keys.py`；提示条目以 `{esc}` 这类占位符引用它，由 `messages.hint()`
注入）、样式 token 与字形值、slash 命令名 / 工具名 / 事件 kind / `austere://` scheme、
`key=value` 元数据的字段名、计数短语的名词键与时态键（住 `wordforms.py`）、
时长单位这类数字格式符号、正则 / 子进程实参 / 外部脚本载荷、以及 `raise` 的
异常消息（面向开发者，不进渲染路径）。

条目里的字面花括号必须转义成 `{{` / `}}`——`text()` 走 `format_map`。
"""

from __future__ import annotations

MESSAGES: dict[str, str] = {
    "console.terminal_title": "Austere",
    # ── adapter：选单标题与单行通知 ────────────────────────────────────
    "adapter.kill_failed": "kill failed: {error}",
    "adapter.steer.attachments": "/steer takes text only; send attachments as a new message",
    "adapter.steer.closed": "the turn already finished; /steer text will be sent as a new message",
    "adapter.steer.returned": "unsent /steer text was put back in the input box",
    "adapter.steer.returned_line": "unsent /steer: {text}",
    "adapter.steer.usage": "usage: /steer <text>",
    "adapter.select.checkpoint.title": "select rollback point",
    "adapter.select.rollback.cancel": "cancel",
    "adapter.select.rollback.conversation.hint": "keep workspace files",
    "adapter.select.rollback.conversation.label": "conversation only",
    "adapter.select.rollback.files.hint": "restore tracked file changes",
    "adapter.select.rollback.files.label": "conversation + files",
    # 回滚预览的字段名：与选单同住动态区，选完随菜单一起擦除。
    "adapter.select.rollback.preview.changes": "file changes",
    "adapter.select.rollback.preview.conflict": "conflict",
    "adapter.select.rollback.preview.no_changes": "none",
    "adapter.select.rollback.preview.side_effects": "unknown external side effects after this checkpoint: {tools}",
    "adapter.select.rollback.preview.target": "rollback target",
    "adapter.select.rollback.title": "select rollback scope",
    "adapter.select.run.title": "select run to load/resume",
    "adapter.model.title": "select model",
    "adapter.model.current_context": "current: {provider} / {model}{sep}reasoning: {reasoning}",
    "adapter.model.target_context": "{provider} / {model}{sep}reasoning: {reasoning}",
    "adapter.model.scope": "This process only; remote model capabilities are not probed or verified.",
    "adapter.model.choice": "{provider} / {alias}{sep}{model}{current}",
    "adapter.model.current": " (current)",
    "adapter.model.reasoning_title": "select reasoning",
    "adapter.model.default": "configured default ({reasoning})",
    "adapter.model.default_only": (
        "No adjustable reasoning options are declared for this model; its configured parameters will be preserved."
    ),
    "adapter.model.reasoning_disabled": "This model explicitly disables reasoning controls; nothing changed.",
    "adapter.model.options_disabled": "reasoning_options is empty; adjustable reasoning is disabled by configuration.",
    "adapter.model.budget_only": "This model uses a token budget; configure named reasoning_options to adjust it.",
    "adapter.model.protocol_effort": "Protocol suggestions are not verified; the provider may reject or ignore them.",
    "adapter.model.native_effort": "Other native values: /effort <value>",
    "adapter.effort.result.rejected": (
        "The provider rejected a reasoning parameter for {model}. Current reasoning: {reasoning}; "
        "the local setting has not been reverted."
    ),
    "adapter.effort.result.parameters_rejected": (
        "The provider rejected request parameters for {model}. Current reasoning: {reasoning}; "
        "check the effort setting, but this error does not establish that effort caused the rejection."
    ),
    "adapter.effort.repair_hint": (
        "Use /effort <value> or /effort default to change reasoning, then /resume to retry the failed node. "
        "No automatic fallback or retry was performed."
    ),
    "adapter.effort.repair_blocked": (
        "This paused request is not eligible for direct effort repair; resolve the interrupted turn before "
        "using /effort. No automatic fallback or retry was performed."
    ),
    "stream.llm.parameter_rejection": (
        "The provider rejected request parameters after output began. This turn has ended; "
        "reasoning settings were not reverted. Check /effort and send a new message to continue."
    ),
    "adapter.effort.resume": "Current reasoning: {reasoning}. Use /resume to retry the paused request.",
    "adapter.model.confirm": "confirm model",
    "adapter.model.apply": "apply",
    "adapter.model.vision_unknown": (
        "This model's vision capability is unspecified; image support has not been verified."
    ),
    "adapter.model.result.changed": "model: {model}{sep}reasoning: {reasoning} (this process only)",
    "adapter.model.result.unchanged": "model selection is unchanged: {model}{sep}{reasoning}",
    "adapter.model.result.canceled": "model selection canceled; nothing changed.",
    "adapter.model.result.unavailable": "Model selection is not configured for this session.",
    "adapter.model.result.busy": "A turn or model change is active; wait for it to finish before switching.",
    "adapter.model.result.paused": (
        "Finish or explicitly resolve the interrupted turn before switching models; pending tools were not changed."
    ),
    "adapter.model.result.images": (
        "The current context contains user images, but the selected model does not support vision. "
        "Nothing changed; use /compact first if a summary can replace the images, then retry."
    ),
    "adapter.model.result.context_budget": (
        "The effective context budget must exceed 40,000 tokens to reserve compaction headroom. "
        "Choose a larger budget or model, or set token_budget <= 0 to disable automatic compaction. Nothing changed."
    ),
    "adapter.model.result.reasoning_unavailable": (
        "The selected model explicitly disables reasoning controls. Nothing changed."
    ),
    "adapter.model.result.config_error": (
        "The model or reasoning configuration could not be resolved ({error_type}). "
        "Check its parameters and credential availability; nothing changed."
    ),
    "adapter.model.result.prepare_error": (
        "The new model could not be prepared ({error_type}); the previous selection is still active."
    ),
    "adapter.model.result.cleanup_warning": (
        "Switched to {model}{sep}{reasoning}, but cleanup of a previous client was incomplete; "
        "it will be retried on shutdown."
    ),
    "adapter.model.result.usage": "Use /model without arguments to select a model and reasoning strength.",
    "adapter.effort.result.changed": "reasoning for {model}: {reasoning} (this process only)",
    "adapter.effort.result.unchanged": "reasoning is unchanged for {model}{sep}{reasoning}",
    "adapter.effort.result.canceled": "reasoning adjustment canceled; nothing changed.",
    "adapter.effort.result.unavailable": "Reasoning adjustment is not configured for this session.",
    "adapter.effort.result.busy": "A turn or model change is active; wait for it to finish before adjusting reasoning.",
    "adapter.effort.result.paused": (
        "Finish or explicitly resolve the interrupted turn before adjusting reasoning; pending tools were not changed."
    ),
    "adapter.effort.result.prepare_error": (
        "The reasoning adjustment could not be prepared ({error_type}); the previous setting is still active."
    ),
    "adapter.effort.result.cleanup_warning": (
        "Reasoning for {model} is now {reasoning}, but cleanup of a previous client was incomplete; "
        "it will be retried on shutdown."
    ),
    "adapter.effort.result.default_only": (
        "No adjustable reasoning options are declared for {model}. Current reasoning: {reasoning}; nothing changed."
    ),
    "adapter.effort.result.invalid_option": (
        "That reasoning option is not available for {model}. "
        "Use /effort or /effort <option>. Available options: {options}"
    ),
    "screens.help.effort": "adjust the current model's reasoning strength (this process only)",
    # ── approval：审批面板的选单与安全审查行 ───────────────────────────
    # `("approve", …)` 元组的第一项是选项 id（标识符），只有第二项进目录；
    # label 与 hint 各自成条，因为它们在同一行里各带各的样式。
    "approval.feedback.empty": "empty feedback — returning to the menu",
    "approval.feedback.hint.back": "empty to go back",
    "approval.feedback.hint.newline": "{ctrl_j} newline",
    "approval.feedback.hint.submit": "{enter} submit",
    "approval.feedback.prompt": "feedback",
    "approval.menu.accept.hint": "run once",
    "approval.menu.accept.label": "accept",
    "approval.menu.approve.hint": "execute the tool",
    "approval.menu.approve.label": "approve",
    "approval.menu.cancel.hint": "return to user",
    "approval.menu.cancel.label": "cancel",
    "approval.menu.plan.approve.hint": "execute the plan",
    "approval.menu.plan.approve.label": "approve",
    "approval.menu.plan.auto_edits.hint": "switch approvals to auto edits",
    "approval.menu.plan.auto_edits.label": "approve + auto edits",
    "approval.menu.plan.cancel.hint": "stay in plan mode",
    "approval.menu.plan.cancel.label": "return to user",
    "approval.menu.plan.revise.hint": "give feedback (multi-line: {ctrl_j})",
    "approval.menu.plan.revise.label": "revise",
    "approval.menu.remember.hint": "allow `{pattern} {ellipsis}` without asking",
    "approval.menu.remember.label": "remember",
    "approval.menu.title": "select an action",
    "approval.frame.plan": "plan review",
    "approval.frame.title": "approval",
    "approval.note.canceled": "canceled",
    "approval.scope.outside_workspace": "outside workspace",
    "approval.scope.git_metadata": "The target is Git metadata and requires approval to modify.",
    "approval.scope.resolved_target": "Resolved target: {target}",
    "approval.remembered_prefix": "remembered bash approval prefix: {prefix}",
    "approval.safety.categories_label": "categories",
    "approval.safety.evidence_label": "evidence",
    "approval.safety.label": "safety review",
    "approval.safety.truncated_command": "truncated command",
    "approval.safety.unavailable": "safety review unavailable",
    "approval.safety.verdict.dangerous": "dangerous",
    "approval.safety.verdict.dangerous_upper": "DANGEROUS",
    "approval.safety.verdict.uncertain": "uncertain",
    # ── blocks：块语法自己的兜底文案 ────────────────────────────────────
    "blocks.diff.no_textual_diff": "(no textual diff)",
    # ── controls / 输入框 ──────────────────────────────────────────────
    "controls.input.clipboard_empty": "clipboard has no image, file, or text",
    "controls.input.copy_done": "copied",
    "controls.input.copy_failed": "could not copy — local clipboard service or utility is unavailable",
    "controls.input.copy_sent": "copy request sent",
    "controls.input.copy_remote": (
        "could not send copy request — no active terminal output; use terminal-native selection"
    ),
    "controls.input.copy_remote_failed": "could not send copy request — terminal output failed",
    "controls.input.copy_disabled": "SSH copying is disabled by AUSTERE_OSC52; use terminal-native selection",
    "controls.input.copy_configuration": (
        "could not copy — set AUSTERE_OSC52 to direct or the tmux/screen chain from inner to outer"
    ),
    "controls.input.copy_too_large": "selection is too large for SSH copying; select less text (UTF-8 limit: 64 KiB)",
    "controls.input.clipboard_too_large": "clipboard image exceeds maximum size of {limit}",
    "controls.input.exit_confirm": "press {ctrl_c} again to exit",
    "controls.input.unread": "{ctrl_end} to bottom {arrow}",
    "screens.help.key.chat_scroll": (
        "scroll chat; mouse wheel also scrolls (use your terminal's selection modifier to copy)"
    ),
    "screens.help.key.chat_edges": "go to the first message / follow the latest content",
    "screens.exit.resume": "Goodbye. You can resume this run with:",
    "screens.exit.memory_only": "Goodbye. Run {run_id} is memory-only and cannot be resumed.",
    "controls.input.paste_discarded": (
        "clipboard paste discarded — input changed while reading; press {alt_v} or {ctrl_v} again"
    ),
    # ── controls / 选单 ────────────────────────────────────────────────
    "controls.select.cancel": "cancel",
    "controls.select.hint.cancel": "{esc} {hint}",
    "controls.select.hint.confirm": "{keys} confirm",
    "controls.select.hint.page": "{left_right} page {current}/{total}",
    # ── controls / 问答 wizard ─────────────────────────────────────────
    # D5：本批原为中文，现已归位到 `zh_CN/catalog.py`，这里是默认 locale 的
    # 英文。`custom_prefix` 不在此列——它拼进工具结果喂模型，按 D24 成了
    # `controls/wizard.py` 里的固定英文常量。
    "controls.wizard.confirm_title": "review and submit",
    "controls.wizard.frame_title": "questions",
    "controls.wizard.custom_row": "your own answer",
    "controls.wizard.custom_row.editing": "your own answer: ",
    "controls.wizard.fallback.custom_prompt": "your own answer",
    "controls.wizard.fallback.prompt": "{index}/{total} {title} {labels} [{key}]your own answer",
    "controls.wizard.goto_gap": "{left_right} go fill it in",
    "controls.wizard.hint.back": "{left_right} back",
    "controls.wizard.hint.cancel": "{esc} cancel",
    "controls.wizard.hint.confirm_input": "{enter} confirm",
    "controls.wizard.hint.discard": "{esc} discard",
    "controls.wizard.hint.move": "{left_right} move",
    "controls.wizard.hint.next": "next row advances",
    "controls.wizard.hint.options": "{up_down} options",
    "controls.wizard.hint.paste": "{alt_v}{key_alt_sep}{ctrl_v} paste",
    "controls.wizard.hint.pick_next": "{enter} pick and advance",
    "controls.wizard.hint.read_options": "{ctrl_page_up}{key_alt_sep}{ctrl_page_down} read options",
    "controls.wizard.hint.submit": "{enter} submit",
    "controls.wizard.hint.switch": "{left_right} switch",
    "controls.wizard.hint.toggle": "{space}{key_alt_sep}{enter} toggle",
    "controls.wizard.multiple": "multi-select",
    "controls.wizard.next_row": "next",
    "controls.wizard.paste.flattened": "line breaks and tabs collapsed into spaces",
    "controls.wizard.paste.not_text": "clipboard has no text to paste",
    "controls.wizard.paste.stripped": "characters that cannot be typed here were removed from the paste",
    "controls.wizard.submit": "submit",
    "controls.wizard.unanswered": "{warning} question {index} is still unanswered",
    "controls.wizard.untitled": "answer question",
    # ── display：流式状态词（轮换词表，D8 裁决保留轮换） ───────────────
    # 存小写形，首字母大写是 `live/animation._execution_row` 对**异质 label**
    # （含 `safety · Read` 这种合成串）的通用排版规则，不是词条形态。
    "display.status.running": "running",
    "display.status.working": "working",
    "display.status.safety": "safety",
    "display.status.thinking": "thinking",
    "display.status.word.composing": "composing",
    "display.status.word.drafting": "drafting",
    "display.status.word.scribbling": "scribbling",
    "display.status.word.shaping": "shaping",
    "display.status.word.spooling": "spooling",
    "display.status.word.unfolding": "unfolding",
    "display.status.word.weaving": "weaving",
    # ── layout：省略脚注（D19 的两族措辞） ─────────────────────────────
    "layout.omitted.earlier": "{ellipsis} {count} earlier {noun} omitted",
    "layout.omitted.more": "{ellipsis} {count} more {noun}",
    # ── live region：执行行、面板与状态栏 ──────────────────────────────
    "live.exec.stop_hint": "{esc} stop",
    "live.more": "+{count} more",
    "transcript.interrupted": "interrupted",
    "transcript.pending_tool": "pending",
    "transcript.details.loading": "loading complete output",
    "transcript.details.earlier": "not buffered: {lines}; recheck after execution",
    "transcript.details.unavailable": "complete output unavailable: {reason}",
    "transcript.details.truncated": "saved preview may be incomplete; the complete result is unavailable",
    "transcript.details.inline_unsaved": "answer was not saved; showing the inline result",
    "transcript.details.background_prefix": "status: {status}\noutput:\n",
    "controls.input.details_expanded": "tool details expanded ({ctrl_o} to collapse)",
    "controls.input.details_collapsed": "tool summaries ({ctrl_o} to expand)",
    "screens.help.key.tool_details": "toggle tool summaries / complete details",
    "live.panel.detail.brief": "brief",
    "live.panel.detail.command": "command",
    "live.panel.detail.no_output": "no output yet",
    "live.panel.detail.task": "task",
    "live.panel.keys.back": "{left}{key_alt_sep}{esc} back",
    "live.panel.keys.close": "{left}{key_alt_sep}{esc} close",
    "live.panel.keys.kill": "{kill} kill",
    "live.panel.keys.open": "{enter} open",
    "live.panel.keys.select": "{up_down} select",
    "live.panel.keys.switch": "{tab} switch",
    "live.panel.kill_hint": "press {kill} again to kill",
    "live.panel.more_above": "{arrow} {count} more",
    "live.panel.more_below": "{arrow} {count} more",
    "live.panel.title.running": "{count} running",
    "live.panel.title.state.completed": "completed",
    "live.panel.title.state.ended": "ended",
    "live.panel.title.state.killed": "killed",
    "live.panel.title.state.running": "running",
    "live.panel.title.shell": "background commands",
    "live.panel.title.subagent": "subagents",
    "live.status.plan": "plan",
    # ── notice：app 交来的结构化单行提示（`notice.<code>`） ─────────────
    # code 与参数名登记在 `austere/app/notices.py` 的 NOTICE_SPECS；级别（info /
    # error / hint）决定样式，不进文案。
    "notice.approval.mode": "approval mode: {mode}",
    "notice.approval.prefix_store_error": "{error}",
    "notice.attach.attached": "attached: {name}",
    "notice.attach.invalid": "{error}",
    "notice.attach.not_a_file": "attachment is not a file: {path}",
    "notice.attach.not_found": "attachment not found: {path}",
    "notice.attach.unavailable": "/attach is only available in the interactive REPL.",
    "notice.attach.usage": "usage: /attach <path>",
    "notice.attachments.discarded": (
        "discarded {count} pasted attachment(s): this input did not send them. "
        "Paste again (Ctrl+V) with the message that should carry them."
    ),
    "notice.checkpoints.empty": "no conversation checkpoints are available.",
    "notice.checkpoints.item": "- {label}",
    "notice.checkpoints.title": "conversation checkpoints:",
    "notice.command.unknown": "unknown command: {command}. type /help for available commands.",
    "notice.compact.usage": "usage: /compact",
    "notice.delete_run.usage": "usage: /delete-run <run_id>",
    "notice.logging.file_unavailable": "log file unavailable ({path}); warnings are shown here in full",
    "notice.plan.usage": "usage: /plan <task> (plan mode is off)",
    "notice.prune_runs.usage": "usage: /prune-runs --done",
    "notice.resume.canceled": "resume canceled.",
    "notice.resume.no_runs": "no saved runs to load or resume. Use /resume <run_id> if you know the id.",
    "notice.rollback.attachments_not_restored": (
        "the rolled-back turn's attachments were not restored; re-paste them to send it again."
    ),
    "notice.rollback.canceled": "rollback canceled.",
    "notice.rollback.checkpoint_not_found": "checkpoint not found: {checkpoint}",
    "notice.rollback.incomplete": (
        "a rollback is incomplete; use /rollback --retry or /rollback --abandon before choosing another checkpoint."
    ),
    "notice.rollback.usage": (
        "usage: /rollback [checkpoint_id|--last-turn] [--force] | /rollback --retry [--force] | /rollback --abandon"
    ),
    "notice.sandbox.unavailable": "sandbox mode unavailable (no OS sandbox backend on this platform); using host mode",
    "notice.sandbox.writable_ignored": "sandbox.writable is ignored in host mode (writes are unrestricted there)",
    "notice.skills.empty": (
        "no skills found. Add a SKILL.md under ~/.austere/skills/<name>/ or <workspace>/.austere/skills/<name>/."
    ),
    "notice.skills.item": "- {name} ({source}): {description}",
    "notice.skills.reloaded": "skills reloaded.",
    "notice.skills.title": "available skills:",
    "notice.steer.idle_sent": "no turn is running; sending /steer text as a new message",
    "notice.steer.usage": "usage: /steer <text>",
    "notice.turn.error": "{error}",
    "notice.turn.resume_failed_node": "Use /resume to retry from the failed node.",
    "notice.turn.step_limit": "Send a new prompt to redirect, or type /resume to keep running from where it stopped.",
    # ── screens / banner + help 命令节 ─────────────────────────────────
    # 横幅的常驻提示与 /help 命令节的说明列。命令写法（`/exit, /quit`）是标识
    # 符，不进目录；键位名住在 `keys.py`，条目以 `{esc}` 这类具名占位符引用它
    # （D22/D23），由 `messages.hint()` 注入。
    "screens.banner.hint.approval": "{shift_tab} approval",
    "screens.banner.hint.clear_input": "{ctrl_l} clears input",
    "screens.banner.hint.exit": "/exit to quit",
    "screens.banner.hint.help": "/help for commands",
    "screens.banner.hint.newline": "{ctrl_j} newline",
    "screens.banner.hint.paste": "{alt_v}{key_alt_sep}{ctrl_v} paste",
    "screens.help.approval": "cycle approval mode: manual / auto edits / auto",
    "screens.help.attach": "attach an image to the next prompt",
    "screens.help.checkpoints": "list conversation rollback points",
    "screens.help.clear": "clear conversation",
    "screens.help.compact": "summarize the conversation to compact context",
    "screens.help.delete_run": "delete a saved run snapshot",
    "screens.help.exit": "exit the repl",
    "screens.help.messages": "print history items",
    "screens.help.model": "switch model and reasoning strength for this process",
    "screens.help.plan": "enter plan mode (persists across turns); bare /plan exits",
    "screens.help.prune_runs": "delete completed run snapshots",
    "screens.help.resume": "load a run; continue if executable",
    "screens.help.rollback": "choose a rollback point and scope",
    "screens.help.runs": "list saved run snapshots",
    "screens.help.save": "save current run snapshot",
    "screens.help.skill": "list / reload skills, or load one",
    "screens.help.stats": "run / step / token stats",
    "screens.help.steer": "add instructions to the running turn at its next safe point",
    "screens.help.summary": "print latest summary",
    "screens.help.tools": "list available tools",
    # ── screens / help 键位节 ──────────────────────────────────────────
    # D23：banner 保持精选一行，/help 列全每一个绑定。左列的键位写法由
    # `keys.key_syntax()` 拼（标识符，不进目录），这里只有说明列。
    "screens.help.key.approval": "cycle approval mode",
    "screens.help.key.chips": "focus the background-task chips on the status row",
    "screens.help.key.clear_input": "clear the input",
    # 说明要按不变量 9 的口径写：数字是「跳到第 N 行并触发它」，面板是那条规则
    # 的**例外**（没有行级主动作，只落到选中）。反过来写最危险——用户会以为在
    # 审批菜单里按 2 只是移光标，实际是一次确认。
    "screens.help.key.digits": "jump to the Nth row and take it (the task panel only moves the selection)",
    "screens.help.key.eof": "exit the repl",
    "screens.help.key.interrupt": "stop the turn; on an idle prompt clear the line, press again to exit",
    "screens.help.key.newline": (
        "insert a newline (compatible terminals are detected automatically; "
        "{shift_enter} needs distinct terminal input; {ctrl_j} is the fallback)"
    ),
    "screens.help.key.panel_back_open": "task panel: {left} back one level, {right} open the selected task",
    "screens.help.key.panel_kill": "task panel: kill the selected task (press twice)",
    "screens.help.key.panel_select": "task panel: select a row",
    "screens.help.key.panel_switch": "task panel: switch groups",
    "screens.help.key.paste": "paste the system clipboard (use {alt_v} in Windows Terminal)",
    "screens.help.key.rollback": "open /rollback",
    "screens.help.key.send": "send the message; open the panel on a focused chip",
    "screens.help.key.stop": "stop the turn, or retract a queued line",
    "screens.help.key.vim": "aliases for the arrow keys in menus, the wizard and the task panel",
    # ── screens / 屏级标题 ─────────────────────────────────────────────
    "screens.title.approved_plan": "approved plan",
    "screens.title.help": "commands",
    "screens.title.history": "history",
    "screens.title.keys": "keys",
    "screens.title.runs": "runs",
    "screens.title.stats": "stats",
    "screens.title.summary": "summary",
    "screens.title.tools": "tools",
    # ── screens / key_value 列表的标签列 ───────────────────────────────
    # `key=value` 内联元数据（`name=` / `provider=` / `risk=` / `budget=`）是
    # 字段名不是标签，按 D10 留在渲染层。
    "screens.field.artifacts": "artifacts",
    "screens.field.cache_hit_rate": "cache hit rate",
    "screens.field.context": "context",
    "screens.field.context_estimate": "context estimate",
    "screens.field.context_overflow": "context overflow",
    "screens.field.error": "error",
    "screens.field.graph": "graph",
    "screens.field.history_items": "history items",
    "screens.field.last_prompt_tokens": "last reported prompt tokens",
    "screens.field.node": "node",
    "screens.field.run": "run",
    "screens.field.status": "status",
    "screens.field.steps": "steps",
    "screens.field.steps_by_node": "steps by node",
    "screens.field.summaries": "summaries",
    "screens.field.summary": "summary",
    "screens.field.updated": "updated",
    "screens.field.usage_tokens": "usage tokens",
    "screens.field.workspace": "workspace",
    "screens.stats.timing.avg": "avg {value}",
    "screens.stats.timing.max": "max {value}",
    "screens.stats.timing.total": "total {value}",
    # ── screens / 空态与单行通知 ───────────────────────────────────────
    # D6：/messages 与 /tools 按注册名显示（原始名就是工具身份，喂审批标题、
    # 安全审查与审计记录的也是它），屏上加一行说明把这件事讲明白。
    "screens.listing.raw_tool_names": "tool names on this screen are the registered names, not display labels",
    "screens.notice.error_prefix": "error",
    "screens.notice.warning_prefix": "warning",
    "screens.runs.empty": "no saved runs.",
    "screens.summary.empty": "no summary yet.",
    "screens.wake.finished": "background task finished",
    "screens.wake.finished_count": "{tasks} finished",
    "screens.wake.killed_by_signal": "killed by signal {signal}",
    # ── stream / llm 生命周期 ──────────────────────────────────────────
    "stream.steer.label": "steer",
    "stream.steer.pending": "steer",
    "stream.llm.interrupted.label": "interrupted",
    "stream.llm.interrupted.message": "model stream closed before completion",
    "stream.llm.retry.delay_soon": "soon",
    "stream.llm.retry.label": "retry",
    "stream.llm.retry.mid_stream": "stream failed mid-response; restarting in {delay}s",
    "stream.llm.retry.mid_stream_partial": (
        "stream failed mid-response; text above is from a discarded attempt — restarting in {delay}s"
    ),
    "stream.llm.retry.network_error": "network error",
    "stream.llm.retry.unstable": "network unstable; retrying in {delay}s",
    # ── stream / node 生命周期 ─────────────────────────────────────────
    "stream.node.compact.done": "done",
    "stream.node.compact.summarizing": "summarizing",
    "stream.node.failed": "failed",
    "stream.node.no_error_message": "(no error message)",
    # ── stream / 后台与 kill 通知 ──────────────────────────────────────
    "stream.notify.answer_at": "answer (if any) at",
    "stream.notify.background_killed": "background task killed by user",
    "stream.notify.killed_by_user": "Killed by user",
    "stream.notify.output_saved_at": "output saved at",
    "stream.notify.subagent_finished": "background subagent task finished",
    # ── stream / 只读批次与工具输出窗口 ────────────────────────────────
    "stream.read_batch.depth": "depth {depth}",
    "stream.tool_output.empty": "(no output yet)",
    "stream.tool_output.label": "output",
    "stream.tool_output.latest": "latest {lines}",
    # ── stream / 工具生命周期 ──────────────────────────────────────────
    "stream.tool.denied": "denied",
    "stream.tool.no_reason": "(no reason)",
    "stream.tool.no_retry": "{reason}. This call will not be retried automatically.",
    "stream.tool.policy_denied": "policy denied",
    "stream.tool.unknown_after_crash": "unknown after crash",
    "stream.tool.unknown_result": "tool result is unknown",
    "stream.tool.unknown_risk": "unknown risk",
    # ── stream / turn 完成标记 ─────────────────────────────────────────
    # 轮换的成功词（D8 裁决保留轮换）。目录直接存显示形，渲染层不再做
    # `.capitalize()`——大小写变换是 locale 敏感的形态操作。
    "stream.turn.background": "{parts} in background",
    "stream.turn.done.all_set": "All set",
    "stream.turn.done.complete": "Complete",
    "stream.turn.done.done": "Done",
    "stream.turn.done.finished": "Finished",
    "stream.turn.done.wrapped_up": "Wrapped up",
    # ── tools：跨域共用 ─────────────────────────────────────────────────
    "tools.approval.no_arguments": "(no arguments)",
    "tools.result.exit_code": "exit {code}",
    # ── tools / reminders ──────────────────────────────────────────────
    "tools.reminder.notice_title": "Reminder {id}",
    "tools.reminder.delivered_at": "Delivered: {time}",
    "tools.reminder.final": "final notification",
    "tools.reminder.no_further": "No further notifications.",
    "tools.reminder.reason_restart": "Session restored; no further notifications.",
    "tools.reminder.reason_rollback": "Session rolled back; no further notifications.",
    "tools.reminder.active": "active",
    "tools.reminder.canceled": "canceled",
    "tools.reminder.completed": "completed",
    "tools.reminder.invalidated": "no longer active",
    "tools.reminder.created": "created",
    "tools.reminder.pending": "due, awaiting delivery",
    "tools.reminder.counts": "{delivered}/{limit} delivered",
    "tools.reminder.interval": "interval {interval}",
    "tools.reminder.next_due": "Next due: {time}",
    "tools.reminder.session_only": "this session only",
    "tools.reminder.empty": "No active reminders.",
    "tools.reminder.unavailable": "Result details unavailable.",
    # ── tools / execution ──────────────────────────────────────────────
    "tools.execution.in_sandbox": "in sandbox",
    "tools.execution.missing_command": "missing argument: command",
    "tools.execution.out_of_sandbox": "out of sandbox",
    # ── tools / filesystem ─────────────────────────────────────────────
    "tools.filesystem.list.depth": "{path} (depth {depth})",
    "tools.filesystem.read.image": "{path} ({summary})",
    "tools.filesystem.read.image_summary": "{mime} {width}x{height}, {size}",
    "tools.filesystem.read.image_summary_no_dims": "{mime}, {size}",
    "tools.filesystem.update.diff_no_context": "diff (no file context)",
    "tools.filesystem.update.missing_old_string": "missing argument: old_string",
    "tools.filesystem.update.will_not_apply": "will not apply: {error}",
    "tools.filesystem.write.missing_content": "missing argument: content",
    "tools.filesystem.write.new_file": "new file",
    "tools.filesystem.write.overwrite": "overwrite existing file",
    "tools.filesystem.write.preview_unavailable": "preview unavailable",
    # ── tools / interaction ────────────────────────────────────────────
    "tools.interaction.answered": "answered",
    # 问题标题与答案之间的标点。它随语言变（中文是全角冒号），所以是条目而不是
    # 排版原语（D24）——与之相对，工具结果里 `- <id>: <text>` 的半角冒号是线格式，
    # 由 `_ask_question_answer_rows` 解析，两者不能混为一谈。
    "tools.interaction.answer_sep": ": ",
    "tools.interaction.canceled": "user question canceled",
    # ── tools / plan ───────────────────────────────────────────────────
    "tools.plan.already_active": "already in plan mode; continue the current plan",
    "tools.plan.approved": "plan approved",
    "tools.plan.empty": "(empty plan)",
    "tools.plan.executing": "executing",
    "tools.plan.file_label": "plan file",
    "tools.plan.not_approved": "plan not approved",
    "tools.plan.preview_error": "{error} — deny and ask for write_plan",
    "tools.plan.preview_unavailable": "plan file preview unavailable",
    "tools.plan.ready_for_review": "plan ready for review",
    "tools.plan.review": "plan review",
    # ── tools / subagent ───────────────────────────────────────────────
    "tools.subagent.completed": "completed",
    "tools.subagent.partial": "partial",
    "tools.subagent.failed": "failed",
    "tools.subagent.timed_out": "timed out",
    "tools.subagent.background": "background",
    "tools.subagent.task_id": "task {task_id}",
    # ── tools / utility ────────────────────────────────────────────────
    "tools.utility.date.diff_days": "{start} to {end} = {days}",
    "tools.utility.empty_result": "(empty)",
    "tools.utility.json.path": "path {path}",
    "tools.utility.json.value_label": "value",
    "tools.utility.regex.ignore_case": "ignore case",
    "tools.utility.regex.no_matches": "no matches",
    "tools.utility.regex.truncated": "truncated",
    "tools.utility.text_count.substring": "substring {value}",
    "tools.utility.time.format": "format {format}",
    # ── tools / web ────────────────────────────────────────────────────
    "tools.web.fetch.completed": "completed",
    "tools.web.fetch.partial": "partially read",
    "tools.web.fetch.failed": "failed",
    "tools.web.fetch.timed_out": "timed out",
    "tools.web.fetch.cache_hit": "cached page",
    "tools.web.fetch.content_truncated": "content truncated",
    "tools.web.fetch.extracted": "extracted {chars}",
    "tools.web.fetch.notice_label": "notice",
    "tools.web.fetch.type_label": "type",
    "tools.web.search.answer_label": "answer",
    "tools.web.search.no_title": "(no title)",
}

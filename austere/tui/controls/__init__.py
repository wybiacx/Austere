"""prompt_toolkit 控件层（层 ⑤）。

阶段 4 先落了样式表（`style.py`，由 theme token 派生），阶段 9D 把控件本体从
`prompt.py` / `input_app.py` 迁入：

- `style` ── PROMPT_STYLE，由 theme token 派生
- `completion` ── slash 命令补全
- `history` ── 输入历史与它的持久化
- `select` ── 箭头选择菜单
- `wizard` ── ask_user_question 向导与它的装配
- `inline_editor` ── 向导自定义答案行的文本模型（阶段 11）
- `input_app` ── 常驻输入框：type-ahead 队列、粘贴、chip/面板导航
- `input_keys` ── 输入框的全部键位绑定

包门面只做再导出（不变量 14）。包内模块之间一律走具体模块路径而不是本文件，
否则「门面 → 子模块 → 门面」就是一条环。`inline_editor` 不在再导出之列——包外
没有消费者，门面只承接跨包的 import 路径，不为整齐而列全模块。
"""

from austere.tui.controls.completion import V2CommandCompleter
from austere.tui.controls.history import INPUT_HISTORY_PATH, create_input_history
from austere.tui.controls.input_app import PanelNavState, ReplInputController
from austere.tui.controls.input_keys import build_input_key_bindings
from austere.tui.controls.select import build_select_app
from austere.tui.controls.style import PROMPT_STYLE
from austere.tui.controls.wizard import (
    answer_text,
    build_question_wizard_app,
    option_id,
    option_label,
    question_wizard_view,
    run_question_wizard_fallback,
)

__all__ = [
    "INPUT_HISTORY_PATH",
    "PROMPT_STYLE",
    "PanelNavState",
    "ReplInputController",
    "V2CommandCompleter",
    "answer_text",
    "build_input_key_bindings",
    "build_question_wizard_app",
    "build_select_app",
    "create_input_history",
    "option_id",
    "option_label",
    "question_wizard_view",
    "run_question_wizard_fallback",
]

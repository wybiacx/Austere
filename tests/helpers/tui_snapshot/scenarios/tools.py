"""tools 族 — 每个注册 renderer 的 call/result 快照。

`FIXTURES` 为 `tool_renderers._REGISTRY` 的每个名字给一条 canonical 调用与
ok 结果；meta-test 断言两个集合相等，注册新 renderer 时此处必须补 fixture。
专项场景覆盖错误块、diff、截断与宽度变体。
"""

from __future__ import annotations

import json
from typing import Any

from austere.tui.tools import ToolRenderContext, get_renderer
from tests.helpers.tui_snapshot.registry import Scenario, register
from tests.helpers.tui_snapshot.scenarios._common import (
    PLAN_DOCUMENT,
    SHA256_HELLO,
    print_marker,
    print_renderable,
)

_UPDATE_DIFF = (
    "--- src/main.py\n"
    "+++ src/main.py\n"
    "@@ -12,7 +12,7 @@\n"
    " def handler(event):\n"
    "-    retries = 30\n"
    "+    retries = 60\n"
    "     return dispatch(event)\n"
)

_EXPLORE_COST = {
    "model": "deepseek-chat",
    "steps": 4,
    "tool_calls": 7,
    "duration_ms": 41000,
    "usage": {"total_tokens": 15234, "cache_hit_rate": 0.62},
    "uri": "austere://subagent/c4e116659635.md",
}

#: 工具名 → (arguments, result 字段)。result 支持 status/text/display_diff/
#: display_metadata，缺省 status="ok"、text=""。
FIXTURES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    # filesystem
    "read_file": ({"file_path": "src/main.py", "offset": 1, "limit": 200}, {}),
    "find_files": ({"path": "src", "include": "*.py"}, {}),
    "list_directory": ({"path": ".", "depth": 2}, {}),
    "grep": ({"pattern": "TODO", "path": "src"}, {}),
    "rg": ({"pattern": "def handler", "path": "src"}, {}),
    "file_info": ({"file_path": "pyproject.toml"}, {}),
    "write_file": (
        {"file_path": "src/new_module.py", "content": "def hello():\n    return 'hi'\n"},
        {"text": "wrote src/new_module.py"},
    ),
    "update_file": (
        {"file_path": "src/main.py", "old_string": "retries = 30", "new_string": "retries = 60"},
        {"text": "updated src/main.py", "display_diff": _UPDATE_DIFF},
    ),
    # execution
    "run_bash": (
        {"command": "echo hello", "explanation": "打个招呼", "timeout": 30},
        {"text": "hello\n[exit code: 0]"},
    ),
    "bash": (
        {"command": "uv run pytest -q", "explanation": "确认没回归"},
        {"text": "42 passed in 3.21s\n[exit code: 0]"},
    ),
    "shell": ({"command": "Get-ChildItem"}, {"text": "src\ntests\n[exit code: 0]"}),
    "bash_output": ({"task_id": "b8bb766dc4b2"}, {"text": "status: running\nserver listening on :8080"}),
    "shell_output": ({"task_id": "b8bb766dc4b2"}, {"text": "status: completed\nexit code: 0"}),
    "bash_kill": ({"task_id": "b8bb766dc4b2"}, {"text": "killed task 'b8bb766dc4b2'"}),
    "shell_kill": ({"task_id": "b8bb766dc4b2"}, {"text": "killed task 'b8bb766dc4b2'"}),
    # session reminders
    "reminder_create": (
        {"message": "Check deploy [pending]", "delay_seconds": 60, "max_notifications": 3},
        {
            "text": "Reminder created. This session only.\n"
            + json.dumps(
                {
                    "id": "abc123",
                    "message": "Check deploy [pending]",
                    "delay_seconds": 60,
                    "max_notifications": 3,
                    "notifications_delivered": 0,
                    "status": "active",
                    "next_due_at": "2026-09-27T16:01:00+08:00",
                }
            )
        },
    ),
    "reminder_list": (
        {},
        {
            "text": json.dumps(
                [
                    {
                        "id": "abc123",
                        "message": "Check deploy [pending]",
                        "delay_seconds": 60,
                        "max_notifications": 3,
                        "notifications_delivered": 1,
                        "status": "active",
                        "next_due_at": "2026-09-27T16:02:00+08:00",
                        "pending": True,
                    }
                ]
            )
        },
    ),
    "reminder_cancel": (
        {"reminder_id": "abc123"},
        {
            "text": json.dumps(
                {
                    "id": "abc123",
                    "message": "Check deploy [pending]",
                    "delay_seconds": 60,
                    "max_notifications": 3,
                    "notifications_delivered": 1,
                    "status": "canceled",
                    "next_due_at": None,
                }
            )
        },
    ),
    # safe utilities
    "calculator": ({"expression": "1+2*3"}, {"text": "7"}),
    "calculate": ({"expression": "sqrt(144)"}, {"text": "12.0"}),
    "get_current_time": ({"format": "%Y-%m-%d"}, {"text": "2023-11-14"}),
    "text_count": (
        {"text": "hello world", "substring": "o"},
        {"text": json.dumps({"characters": 11, "words": 2, "lines": 1, "substring_occurrences": 2})},
    ),
    "date_math": (
        {"operation": "add_days", "date_value": "2026-01-01", "days": 30},
        {
            "text": json.dumps(
                {
                    "operation": "add_days",
                    "input": "2026-01-01",
                    "days": 30,
                    "result": "2026-01-31",
                    "weekday": "Saturday",
                }
            )
        },
    ),
    "hash_text": (
        {"text": "hello", "algorithm": "sha256"},
        {
            "text": json.dumps(
                {
                    "algorithm": "sha256",
                    "bytes": 5,
                    "hex": SHA256_HELLO,
                }
            )
        },
    ),
    "json_parse": (
        {"text": '{"a": {"b": [1, 2, 3]}}', "path": "$.a.b"},
        {"text": json.dumps({"type": "list", "path": "$.a.b", "value": [1, 2, 3]})},
    ),
    "regex_match": (
        {"pattern": "l+", "text": "hello all", "ignore_case": True},
        {
            "text": json.dumps(
                {
                    "matched": True,
                    "match_count_returned": 2,
                    "truncated": False,
                    "matches": [{"span": [2, 4], "match": "ll"}, {"span": [7, 9], "match": "ll"}],
                }
            )
        },
    ),
    # web
    "web_search": (
        {"query": "rust async runtime", "max_results": 5},
        {
            "text": (
                "[Answer]\nTokio 是目前最常用的 Rust 异步运行时。\n"
                "[Results]\n"
                "1. Tokio - An asynchronous Rust runtime\nURL: https://tokio.rs/\n"
                "2. async-std\nURL: https://async.rs/"
            )
        },
    ),
    "web_fetch": (
        {"url": "https://example.com/docs", "max_chars": 2000},
        {
            "text": (
                "[Fetch]\nStatus: 200\nContent-Type: text/html; charset=utf-8\n"
                "Extracted-Characters: 1234\nContent-Truncated: false\n"
                "Final URL: https://example.com/docs\n"
                "[Content]\nExample Domain 的文档正文摘录。"
            )
        },
    ),
    # git（只读，成功静默走 2b 批次）
    "git_status": ({}, {}),
    "git_log": ({"ref": "HEAD", "max_count": 5, "include_body": True}, {}),
    "git_diff": ({"from_ref": "main", "to_ref": "feature", "stat": True}, {}),
    "git_show": ({"ref": "abc1234", "stat": True}, {}),
    "git_refs": ({"ref_type": "branch"}, {}),
    # skill / plan / question
    "skill": ({"name": "deploy"}, {}),
    "enter_plan_mode": ({"task": "重构 TUI 主题层"}, {"text": "plan mode entered"}),
    "write_plan": ({"name": "tui-refactor"}, {"text": "wrote austere://plans/tui-refactor.md (58 chars)"}),
    "update_plan": ({"name": "tui-refactor"}, {"text": "wrote austere://plans/tui-refactor.md (72 chars)"}),
    "exit_plan_mode": (
        {},
        {
            "text": "wrote austere://plans/tui-refactor.md (58 chars)",
            "display_metadata": {"plan_document": PLAN_DOCUMENT},
        },
    ),
    "ask_user_question": (
        {"questions": [{"id": "q1", "question": "选哪个方案？", "options": [{"id": "a", "label": "方案 A"}]}]},
        {"text": "- q1: 方案 A"},
    ),
    # subagent
    "explore": (
        {"task": "找到 foo() 的全部调用点，并说明每处的上下文", "task_summary": "查 foo() 调用点"},
        {
            "text": "`foo()` 共有 3 个调用点：\n\n- `src/api/a.py:12`\n- `src/api/b.py:40`\n- `tests/test_a.py:7`",
            "display_metadata": {"subagent": _EXPLORE_COST},
        },
    ),
    "subagent_kill": ({"task_id": "c4e116659635"}, {"text": "killed subagent task 'c4e116659635'"}),
    # task tools（成功静默，面板另测）
    "task_create": ({"subject": "写快照场景", "description": "覆盖全部 renderer"}, {}),
    "task_list": ({}, {}),
    "task_get": ({"taskId": "1"}, {}),
    "task_update": ({"taskId": "1", "status": "completed"}, {}),
}


def _tool_scenario(name: str, arguments: dict[str, Any], result: dict[str, Any]):
    def run() -> None:
        renderer = get_renderer(name)
        ctx = ToolRenderContext(name=name, arguments=arguments)
        print_renderable(renderer.render_call(ctx))
        print_marker("result")
        result_ctx = ToolRenderContext(
            name=name,
            arguments=arguments,
            status=str(result.get("status", "ok")),
            result_text=str(result.get("text", "")),
            display_diff=str(result.get("display_diff", "")),
            display_metadata=dict(result.get("display_metadata", {})),
        )
        print_renderable(renderer.render_result(result_ctx))

    return run


for _name, (_arguments, _result) in FIXTURES.items():
    register(
        Scenario(
            name=f"tool-{_name.replace('_', '-')}",
            family="tools",
            run=_tool_scenario(_name, _arguments, _result),
            covers=(f"renderer:{_name}",),
        )
    )


# ── 专项：错误块、diff、截断、宽度变体 ───────────────────────────────────────


def _result_ctx(name: str, arguments: dict[str, Any], **fields: Any) -> ToolRenderContext:
    return ToolRenderContext(name=name, arguments=arguments, **fields)


def _ok_ctx(name: str, arguments: dict[str, Any], text: str) -> ToolRenderContext:
    """ok 结果的常用形状；计数场景大多只需要「参数 + 结果文本」两样。"""
    return _result_ctx(name, arguments, status="ok", result_text=text)


def _bash_failure_tail() -> None:
    arguments = {"command": "uv run pytest tests/broken -q", "explanation": "复现失败"}
    lines = [f"collected item {index}" for index in range(1, 9)]
    text = "\n".join([*lines, "AssertionError: expected 1 got 2", "[exit code: 1]"])
    ctx = _result_ctx("bash", arguments, status="ok", result_text=text)
    print_renderable(get_renderer("bash").render_merged_result(ctx, duration_ms=420))


register(Scenario(name="special-bash-failure-tail", family="tools", run=_bash_failure_tail))


def _bash_long_command_narrow() -> None:
    arguments = {
        "command": "uv run pytest tests/tui tests/core tests/app --maxfail=3 -k 'views and not slow' -q",
        "explanation": "窄终端下的两行命令钳位",
    }
    ctx = _result_ctx("bash", arguments, status="ok", result_text="ok\n[exit code: 0]")
    print_renderable(get_renderer("bash").render_merged_result(ctx, duration_ms=1100))


register(Scenario(name="special-bash-narrow-40", family="tools", run=_bash_long_command_narrow, width=40))


def _write_file_overwrite_diff_capped() -> None:
    rows = (
        "\n".join(f"-old line {index}" for index in range(1, 16))
        + "\n"
        + "\n".join(f"+new line {index}" for index in range(1, 16))
    )
    diff = f"--- src/big.py\n+++ src/big.py\n@@ -1,15 +1,15 @@\n{rows}\n"
    arguments = {"file_path": "src/big.py", "content": "…"}
    ctx = _result_ctx("write_file", arguments, status="ok", display_diff=diff)
    print_renderable(get_renderer("write_file").render_result(ctx))


register(Scenario(name="special-write-file-diff-capped", family="tools", run=_write_file_overwrite_diff_capped))


def _update_file_error() -> None:
    arguments = {"file_path": "src/main.py", "old_string": "missing", "new_string": "x"}
    ctx = _result_ctx("update_file", arguments, status="error", result_text="Error: old_string not found")
    print_renderable(get_renderer("update_file").render_result(ctx))


register(Scenario(name="special-update-file-error", family="tools", run=_update_file_error))


def _calculator_error() -> None:
    arguments = {"expression": "1/0"}
    ctx = _result_ctx("calculator", arguments, status="error", result_text="Error: division by zero")
    print_renderable(get_renderer("calculator").render_result(ctx))


register(Scenario(name="special-calculator-error", family="tools", run=_calculator_error))


def _git_log_error() -> None:
    ctx = _result_ctx("git_log", {"ref": "nosuch"}, status="error", result_text="Error: unknown revision 'nosuch'")
    print_renderable(get_renderer("git_log").render_result(ctx))


register(Scenario(name="special-git-log-error", family="tools", run=_git_log_error))


def _explore_partial_failure() -> None:
    arguments = {"task": "梳理配置来源", "task_summary": "梳理配置来源"}
    ctx = _result_ctx(
        "explore",
        arguments,
        status="timeout",
        result_text="[subagent did not finish: timeout after 300s]\n部分结论：配置有两处来源。",
        display_metadata={"subagent": {"steps": 2, "duration_ms": 300000}},
    )
    print_renderable(get_renderer("explore").render_merged_result(ctx))


register(Scenario(name="special-explore-partial-failure", family="tools", run=_explore_partial_failure))


def _explore_spawn_confirmation() -> None:
    arguments = {"task_summary": "查 foo() 调用点", "run_in_background": True}
    ctx = _result_ctx(
        "explore",
        arguments,
        status="ok",
        result_text="spawned",
        display_metadata={"subagent_background": {"task_id": "c4e116659635"}},
    )
    print_renderable(get_renderer("explore").render_result(ctx))


register(Scenario(name="special-explore-spawn-confirmation", family="tools", run=_explore_spawn_confirmation))


def _result_preview_truncation() -> None:
    # generic renderer 的 12 行预览 + 省略脚注。
    text = "\n".join(f"line {index}" for index in range(1, 21))
    ctx = _result_ctx("mcp_lookup", {"query": "x"}, status="ok", result_text=text)
    print_renderable(get_renderer("mcp_lookup").render_result(ctx))
    print_marker("error variant")
    error_ctx = _result_ctx("mcp_lookup", {"query": "x"}, status="error", result_text=text)
    print_renderable(get_renderer("mcp_lookup").render_result(error_ctx))


register(Scenario(name="special-generic-preview-truncation", family="tools", run=_result_preview_truncation))


def _wide_cjk_wrap_narrow() -> None:
    ctx = _result_ctx(
        "explore",
        {"task_summary": "中文宽字符在窄终端下的换行与截断行为验证场景"},
        status="ok",
        result_text="结论：宽字符按 cell 计数换行，不在半个字符处断开。",
        display_metadata={"subagent": {"steps": 1, "duration_ms": 5000}},
    )
    print_renderable(get_renderer("explore").render_merged_result(ctx))


register(Scenario(name="special-explore-cjk-narrow-40", family="tools", run=_wide_cjk_wrap_narrow, width=40))


def _web_search_long_results() -> None:
    results = "\n".join(
        f"{index}. Result title {index}\nURL: https://site{index}.example.com/page" for index in range(1, 8)
    )
    ctx = _result_ctx(
        "web_search",
        {"query": "很长的查询字符串 " * 8},
        status="ok",
        result_text=f"[Answer]\n{'答案很长 ' * 30}\n[Results]\n{results}",
    )
    print_renderable(get_renderer("web_search").render_result(ctx))


register(Scenario(name="special-web-search-overflow", family="tools", run=_web_search_long_results))


def _ask_question_multi_answers() -> None:
    arguments = {
        "questions": [
            {"id": "q1", "question": "部署到哪个环境？", "options": [{"id": "a", "label": "staging"}]},
            {"id": "q2", "question": "要跑迁移吗？", "options": [{"id": "b", "label": "要"}]},
        ]
    }
    # 答案文本按 `user_question.build_answer_text` 实际拼出的形状：连接符与自定义前缀是模型侧
    # 通道，不随 UI locale 变（D24），所以这里是固定英文而不是 `；自定义：`。
    ctx = _result_ctx(
        "ask_user_question", arguments, status="ok", result_text="- q1: staging\n- q2: 要; custom: 先备份"
    )
    print_renderable(get_renderer("ask_user_question").render_result(ctx))


register(Scenario(name="special-ask-question-multi", family="tools", run=_ask_question_multi_answers))


def _exit_plan_denied() -> None:
    ctx = _result_ctx("exit_plan_mode", {}, status="denied", result_text="plan not approved")
    print_renderable(get_renderer("exit_plan_mode").render_result(ctx))


register(Scenario(name="special-exit-plan-denied", family="tools", run=_exit_plan_denied))


def _syntax_highlight_python_write() -> None:
    content = 'import os\n\n\ndef main() -> int:\n    print("hello")\n    return 0\n'
    ctx = _result_ctx("write_file", {"file_path": "src/cli.py", "content": content}, status="ok")
    print_renderable(get_renderer("write_file").render_result(ctx))


register(Scenario(name="special-write-file-python-content", family="tools", run=_syntax_highlight_python_write))


# ── 专项：计数短语的单数分支 ────────────────────────────────────────────────
#
# 每个场景把一条计数短语钉在 n=1（或恰好溢出 1 条）上——单数分支是「一种复数
# 写法」这条不变量最容易破的地方，恒复数写法在别的 n 上都看不出毛病。渲染级而非
# 原语级：场景源码不随格式化器的签名变化，所以对账时这些文件的每一行差异都是
# **行为**差异，不掺源码改动。恒 ≥2 的分支（explore 折叠头、多任务 wake
# notice）另有既存场景守着，它们走格式化器后输出纹丝不动。


def _generic_preview_one_more_line() -> None:
    # _RESULT_PREVIEW_LINES = 12，13 行正好溢出 1 条 → `… 1 more line`。
    text = "\n".join(f"line {index}" for index in range(1, 14))
    print_renderable(get_renderer("mcp_lookup").render_result(_ok_ctx("mcp_lookup", {"query": "x"}, text)))


register(Scenario(name="special-plural-generic-one-more-line", family="tools", run=_generic_preview_one_more_line))


def _bash_failure_one_earlier_line() -> None:
    # _EXEC_RESULT_PREVIEW_LINES = 4 且失败块从尾部读，5 行正好丢 1 条 →
    # `… 1 earlier line omitted`。
    lines = [f"stderr line {index}" for index in range(1, 5)]
    text = "\n".join([*lines, "AssertionError: boom", "[exit code: 1]"])
    ctx = _result_ctx(
        "bash", {"command": "uv run pytest -q", "explanation": "只溢出一行"}, status="ok", result_text=text
    )
    print_renderable(get_renderer("bash").render_merged_result(ctx, duration_ms=310))


register(Scenario(name="special-plural-bash-one-earlier-line", family="tools", run=_bash_failure_one_earlier_line))


def _write_diff_one_more_line() -> None:
    # _WRITE_RESULT_DIFF_LINES = 20；21 行且前 20 行内含 `+`（走简单前缀分支，
    # 不触发 head/gap/tail 拆分）→ `… 1 more diff line`。
    rows = "\n".join(f"-old {index}\n+new {index}" for index in range(1, 11)) + "\n-old 11"
    diff = f"--- src/big.py\n+++ src/big.py\n@@ -1,21 +1,20 @@\n{rows}\n"
    ctx = _result_ctx("write_file", {"file_path": "src/big.py", "content": "…"}, status="ok", display_diff=diff)
    print_renderable(get_renderer("write_file").render_result(ctx))


register(Scenario(name="special-plural-write-diff-one-more-line", family="tools", run=_write_diff_one_more_line))


def _regex_one_match_and_one_more() -> None:
    # 两个分支一屏：头行的 `1 match` / `6 matches` 与正文的 `… 1 more match`。
    # 前者曾是内联 `{'es' if}`、后者曾是括号式 `match(es)`，9B 后同出一个
    # 格式化器——这一屏就是"两套写法并轨后仍各自读对"的证据。
    single = json.dumps(
        {
            "matched": True,
            "match_count_returned": 1,
            "truncated": False,
            "matches": [{"span": [2, 4], "match": "ll"}],
        }
    )
    print_renderable(get_renderer("regex_match").render_result(_ok_ctx("regex_match", {"pattern": "l+"}, single)))
    print_marker("six matches")
    six = json.dumps(
        {
            "matched": True,
            "match_count_returned": 6,
            "truncated": False,
            "matches": [{"span": [index, index + 2], "match": "ll"} for index in range(6)],
        }
    )
    print_renderable(get_renderer("regex_match").render_result(_ok_ctx("regex_match", {"pattern": "l+"}, six)))


register(Scenario(name="special-plural-regex-match-counts", family="tools", run=_regex_one_match_and_one_more))


def _reminder_long_list() -> None:
    template = json.loads(FIXTURES["reminder_list"][1]["text"])[0]
    records = [
        {
            **template,
            "id": f"reminder-{index}",
            "pending": index == 0,
            "message": "检查 [pending] 部署日志并核对服务健康。" * 12,
        }
        for index in range(6)
    ]
    ctx = _ok_ctx("reminder_list", {}, json.dumps(records, ensure_ascii=False))
    print_renderable(get_renderer("reminder_list").render_result(ctx))


for _reminder_width in (40, 80, 120):
    register(
        Scenario(
            name=f"reminder-long-list-{_reminder_width}", family="tools", width=_reminder_width, run=_reminder_long_list
        )
    )


def _web_search_singular_counts() -> None:
    # 三处曾各写各的：调用行 `max_results` 是恒复数（n=1 读作 `1 results`）、
    # 结果头是内联条件、正文脚注是括号式。9B 后三处都读 `1 result` /
    # `2 more results`，一屏看全。
    arguments = {"query": "rust async runtime", "max_results": 1}
    print_renderable(get_renderer("web_search").render_call(ToolRenderContext(name="web_search", arguments=arguments)))
    print_marker("one result")
    one = "[Results]\n1. Tokio\nURL: https://tokio.rs/"
    print_renderable(get_renderer("web_search").render_result(_ok_ctx("web_search", arguments, one)))
    print_marker("six results")
    six = "[Results]\n" + "\n".join(
        f"{index}. Result {index}\nURL: https://s{index}.example.com/" for index in range(1, 7)
    )
    print_renderable(get_renderer("web_search").render_result(_ok_ctx("web_search", arguments, six)))


register(Scenario(name="special-plural-web-search-counts", family="tools", run=_web_search_singular_counts))


def _web_fetch_single_char() -> None:
    arguments = {"url": "https://example.com/docs", "max_chars": 1}
    print_renderable(get_renderer("web_fetch").render_call(ToolRenderContext(name="web_fetch", arguments=arguments)))
    print_marker("result")
    text = (
        "[Fetch]\nStatus: 200\nContent-Type: text/plain\nExtracted-Characters: 1\n"
        "Content-Truncated: true\nFinal URL: https://example.com/docs\n[Content]\nx"
    )
    print_renderable(get_renderer("web_fetch").render_result(_ok_ctx("web_fetch", arguments, text)))


register(Scenario(name="special-plural-web-fetch-single-char", family="tools", run=_web_fetch_single_char))


def _text_count_singular() -> None:
    arguments = {"text": "x"}
    print_renderable(get_renderer("text_count").render_call(ToolRenderContext(name="text_count", arguments=arguments)))
    print_marker("result")
    text = json.dumps({"characters": 1, "words": 1, "lines": 1})
    print_renderable(get_renderer("text_count").render_result(_ok_ctx("text_count", arguments, text)))


register(Scenario(name="special-plural-text-count-singular", family="tools", run=_text_count_singular))


def _hash_single_byte() -> None:
    arguments = {"text": "x", "algorithm": "sha256"}
    print_renderable(get_renderer("hash_text").render_call(ToolRenderContext(name="hash_text", arguments=arguments)))
    print_marker("result")
    text = json.dumps({"algorithm": "sha256", "bytes": 1, "hex": SHA256_HELLO})
    print_renderable(get_renderer("hash_text").render_result(_ok_ctx("hash_text", arguments, text)))


register(Scenario(name="special-plural-hash-single-byte", family="tools", run=_hash_single_byte))


def _date_math_one_day() -> None:
    text = json.dumps({"operation": "diff_days", "date_value": "2026-01-01", "other_date": "2026-01-02", "days": 1})
    print_renderable(get_renderer("date_math").render_result(_ok_ctx("date_math", {"operation": "diff_days"}, text)))


register(Scenario(name="special-plural-date-math-one-day", family="tools", run=_date_math_one_day))


def _explore_cost_singular() -> None:
    # 成本条的 steps / tools / tokens 三个恒复数同时落在 1；千位分隔符那一档由
    # 既存的 tool-explore 场景（15234 tokens）守着。
    ctx = _result_ctx(
        "explore",
        {"task": "确认一处调用", "task_summary": "确认一处调用"},
        status="ok",
        result_text="只有一处调用点：`src/api/a.py:12`。",
        display_metadata={
            "subagent": {
                "model": "deepseek-chat",
                "steps": 1,
                "tool_calls": 1,
                "duration_ms": 3000,
                "usage": {"total_tokens": 1, "cache_hit_rate": 0.0},
            }
        },
    )
    print_renderable(get_renderer("explore").render_merged_result(ctx))


register(Scenario(name="special-plural-explore-cost-singular", family="tools", run=_explore_cost_singular))


def _web_query_cached_partial() -> None:
    arguments = {"query": "Which compatibility conditions apply?", "url": "https://example.com/docs"}
    ctx = _result_ctx(
        "web_fetch",
        arguments,
        status="ok",
        result_text="Compatibility is conditional.",
        display_metadata={
            "web_fetch": {
                "query": arguments["query"],
                "final_url": arguments["url"],
                "cache_hit": True,
                "fetched_at": "2026-09-20T10:00:00+00:00",
                "partial": True,
                "limitation": "Reading budget reached. Later qualifications may remain unread.",
                "source_uri": "austere://web/" + "a" * 64 + ".md",
                "answer_uri": "austere://tool-output/web-fetch-output-example.txt",
                "model": "reader",
                "calls": 2,
                "usage": {"total_tokens": 350},
                "duration_ms": 1200,
            }
        },
    )
    print_renderable(get_renderer("web_fetch").render_result(ctx))


register(Scenario(name="special-web-query-cached-partial", family="tools", run=_web_query_cached_partial))


def _web_query_completed() -> None:
    ctx = _result_ctx(
        "web_fetch",
        {"query": "What are the prices?", "url": "https://example.com/prices"},
        status="ok",
        result_text="The prices are listed below.",
        display_metadata={
            "web_fetch": {
                "final_url": "https://example.com/prices",
                "model": "reader",
                "calls": 1,
                "usage": {"total_tokens": 3276},
                "duration_ms": 12000,
            }
        },
    )
    print_renderable(get_renderer("web_fetch").render_result(ctx))


register(Scenario(name="special-web-query-completed", family="tools", run=_web_query_completed))


def _web_query_failed() -> None:
    for status, metadata in (
        (
            "error",
            {
                "web_fetch_error": {
                    "url": "https://example.com/docs",
                    "duration_ms": 2000,
                    "reason": "Connection refused.",
                }
            },
        ),
        (
            "timeout",
            {
                "web_fetch_error": {
                    "url": "https://example.com/docs",
                    "duration_ms": 180000,
                    "reason": "web_fetch timeout",
                }
            },
        ),
        (
            "error",
            {
                "web_fetch": {
                    "final_url": "https://example.com/docs",
                    "duration_ms": 3000,
                    "limitation": "Web reading did not finish: reader unavailable.",
                    "persist_error": "output store unavailable",
                }
            },
        ),
    ):
        ctx = _result_ctx(
            "web_fetch",
            {"url": "https://example.com/docs", "query": "Read"},
            status=status,
            result_text="No answer was produced.",
            display_metadata=metadata,
        )
        print_renderable(get_renderer("web_fetch").render_result(ctx))


register(Scenario(name="special-web-query-failed", family="tools", run=_web_query_failed))

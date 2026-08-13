"""tools 族 — 每个注册 renderer 的 call/result 快照。

`FIXTURES` 为 `tool_renderers._REGISTRY` 的每个名字给一条 canonical 调用与
ok 结果；meta-test 断言两个集合相等，注册新 renderer 时此处必须补 fixture。
专项场景覆盖错误块、diff、截断与宽度变体。
"""

from __future__ import annotations

import json
from typing import Any

from austere.tui.tool_renderers import ToolRenderContext, get_renderer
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
    # generic renderer 的 12 行预览 + 省略脚注（T2/S4 的现状证据）。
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
    ctx = _result_ctx(
        "ask_user_question", arguments, status="ok", result_text="- q1: staging\n- q2: 要；自定义：先备份"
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

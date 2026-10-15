from __future__ import annotations

from austere.app.views import (
    ShellTaskDetail,
    ShellTaskRow,
    SubagentPanelRow,
    build_context_status_view,
    build_messages_view,
    build_resume_hint,
    build_runs_view,
    build_shell_task_detail,
    build_shell_task_rows,
    build_stats_view,
    build_subagent_panel_rows,
    build_summary_view,
    build_task_panel_rows,
    build_tools_view,
)
from austere.core.context.window import ContextWindow, TruncationReport
from austere.core.persistence import InMemoryRunStore
from austere.core.runtime.step import Step, StepOutput, Usage
from austere.core.tools.contracts.observation import ToolObservation
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.shell import background as shell_background
from austere.core.tools.implementations.shell.background import BackgroundTaskPeek, BackgroundTaskRow
from austere.core.tools.implementations.subagent.background import SubagentTaskRow
from tests.helpers.app_views import (
    _runtime,
)
from tests.helpers.llm_messages import llm_from_dict


def test_views_project_messages_and_summary(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "hello"}))
    runtime.history.append_message(
        llm_from_dict(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"function": {"name": "bash", "arguments": "{}"}}],
            }
        )
    )
    runtime.history.append_tool_observation(
        ToolObservation(
            tool_call_id="call_1",
            tool_name="bash",
            arguments={"command": "echo hi"},
            result=ToolResult(status="ok", text="hi"),
        )
    )
    runtime.history.append_summary("older context")

    messages = build_messages_view(runtime.history)
    assert [item.kind for item in messages.items] == ["message", "message", "tool_result", "summary"]
    assert messages.items[1].tool_names == ("bash",)
    assert messages.items[2].tool_name == "bash"
    assert messages.items[2].tool_status == "ok"

    summary = build_summary_view(runtime.history)
    assert summary.has_summary is True
    assert summary.text == "older context"


def test_views_project_tools_runs_and_stats(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.history.append_message(llm_from_dict({"role": "user", "content": "persist"}))
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="llm",
            inputs=ContextWindow(
                estimated_tokens=75,
                truncation_report=TruncationReport(original_tokens=75, final_tokens=75, overflow_tokens=0),
            ),
            output=StepOutput(text="ok"),
            usage=Usage(
                prompt_tokens=31,
                completion_tokens=11,
                total_tokens=42,
                cache_hit_tokens=20,
                cache_miss_tokens=10,
                cache_write_tokens=4,
            ),
        )
    )
    saved = runtime.save_run()

    tools = build_tools_view(runtime)
    assert [(tool.name, tool.risk) for tool in tools.tools] == [("bash", "runs_code")]

    runs = build_runs_view(runtime)
    assert [(run.run_id, run.graph_name, run.status) for run in runs.runs] == [
        (saved.run_id, "plannable_react", "incomplete")
    ]

    stats = build_stats_view(runtime)
    assert stats.run_id == runtime.run.id
    assert stats.steps == 1
    assert stats.total_tokens == 42
    assert stats.last_reported_prompt_tokens == 31
    assert stats.last_prompt_estimated_tokens == 75
    assert stats.cache_hit_tokens == 20
    assert stats.cache_miss_tokens == 10
    assert stats.cache_write_tokens == 4
    assert stats.cache_hit_rate == 20 / 30
    assert stats.context_tokens == 75
    assert stats.compact_at_tokens == 160000
    assert stats.context_overflow_tokens == 0
    assert stats.steps_by_node == {"llm": 1}


def test_context_status_view_agrees_with_stats_view(tmp_path):
    # The status row polls the narrow projection on every repaint while /stats
    # renders the wide one. They must never report different numbers for the
    # same run — that is why build_stats_view composes this one.
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="gate",
            inputs=ContextWindow(
                estimated_tokens=1234,
                truncation_report=TruncationReport(original_tokens=1300, final_tokens=1234, overflow_tokens=66),
            ),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )

    context = build_context_status_view(runtime)
    stats = build_stats_view(runtime)

    assert context.context_tokens == stats.context_tokens == 1234
    assert context.compact_at_tokens == stats.compact_at_tokens
    assert context.context_overflow_tokens == stats.context_overflow_tokens == 66


def test_context_status_prefers_calibrated_tokens(tmp_path):
    # usage 锚定后:展示口径取校准值(与 compact_at 同单位),overflow 同步
    # 换算;本地原始值仍留在 step 上(下一轮 ratio 的分母)。
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="gate",
            inputs=ContextWindow(
                estimated_tokens=100,
                calibrated_tokens=170,
                truncation_report=TruncationReport(
                    original_tokens=100, final_tokens=100, overflow_tokens=10, calibration_ratio=1.7
                ),
            ),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )

    context = build_context_status_view(runtime)
    stats = build_stats_view(runtime)

    assert context.context_tokens == 170
    assert context.context_overflow_tokens == 17
    assert stats.context_tokens == 170
    assert stats.calibration_ratio == 1.7


def test_post_summary_usage_supersedes_old_steps_and_yields_to_new_gate(tmp_path):
    from austere.core.context.window import ContextUsageSnapshot

    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step("llm", "llm", ContextWindow(estimated_tokens=1000), StepOutput(), Usage(prompt_tokens=1500))
    )
    runtime.run.state.steps.append(
        Step(
            "compact",
            "compact",
            ContextWindow(estimated_tokens=1100),
            StepOutput(post_summary_context=ContextUsageSnapshot(100, 170, 10, 1.7)),
            Usage(prompt_tokens=2000),
        )
    )
    runtime.run.state.steps.append(Step("human", "human", ContextWindow(), StepOutput(), Usage()))

    context = build_context_status_view(runtime)
    stats = build_stats_view(runtime)
    assert context.context_tokens == stats.context_tokens == 170
    assert context.context_overflow_tokens == stats.context_overflow_tokens == 17
    assert stats.calibration_ratio == 1.7
    assert stats.last_reported_prompt_tokens == 1500
    assert stats.last_prompt_estimated_tokens == 1000

    runtime.run.state.steps.append(Step("new-gate", "gate", ContextWindow(estimated_tokens=200), StepOutput(), Usage()))
    assert build_context_status_view(runtime).context_tokens == 200
    assert build_stats_view(runtime).calibration_ratio is None


def test_old_compact_without_snapshot_keeps_existing_fallback(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.extend(
        [
            Step("llm", "llm", ContextWindow(estimated_tokens=1000), StepOutput(), Usage()),
            Step("compact", "compact", ContextWindow(estimated_tokens=1100), StepOutput(), Usage()),
        ]
    )
    assert build_context_status_view(runtime).context_tokens == 1000


def test_context_status_view_falls_back_when_no_gate_or_llm_step_exists(tmp_path):
    # Legacy records without a gate/llm node or post-summary snapshot still
    # report a usable estimate — that is what the second scan in
    # _latest_context_step is for.
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_1",
            node_id="compact",
            inputs=ContextWindow(estimated_tokens=321),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )

    assert build_context_status_view(runtime).context_tokens == 321


def test_context_status_view_is_empty_for_a_run_with_no_steps(tmp_path):
    context = build_context_status_view(_runtime(tmp_path))

    assert context.context_tokens == 0
    assert context.context_overflow_tokens == 0
    assert context.compact_at_tokens > 0


def test_stats_node_timings_aggregate_and_sort(tmp_path):
    runtime = _runtime(tmp_path)
    # A tools-node step duration includes any human approval wait; per-tool
    # execution time lives on ToolResult.duration_ms. The aggregation here is
    # over Step.duration_ms as recorded by the engine.
    durations = [("llm", 1200), ("tools", 400), ("llm", 800), ("gate", 5)]
    for index, (node_id, duration_ms) in enumerate(durations):
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id=node_id,
                inputs=ContextWindow(),
                output=StepOutput(text="ok"),
                usage=Usage(),
                duration_ms=duration_ms,
            )
        )

    stats = build_stats_view(runtime)

    assert [(row.node_id, row.count, row.total_ms, row.avg_ms, row.max_ms) for row in stats.node_timings] == [
        ("llm", 2, 2000, 1000, 1200),
        ("tools", 1, 400, 400, 400),
        ("gate", 1, 5, 5, 5),
    ]


def test_usage_projects_provider_cache_fields():
    deepseek_usage = Usage.from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "total_tokens": 110,
            "prompt_cache_hit_tokens": 64,
            "prompt_cache_miss_tokens": 36,
        }
    )
    openrouter_usage = Usage.from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 75, "cache_write_tokens": 8},
        }
    )
    zero_hit_usage = Usage.from_dict(
        {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 0},
        }
    )

    assert deepseek_usage.cache_hit_tokens == 64
    assert deepseek_usage.cache_miss_tokens == 36
    assert deepseek_usage.cache_hit_rate == 0.64
    assert openrouter_usage.cache_hit_tokens == 75
    assert openrouter_usage.cache_miss_tokens == 25
    assert openrouter_usage.cache_write_tokens == 8
    assert zero_hit_usage.cache_hit_tokens == 0
    assert zero_hit_usage.cache_miss_tokens == 100
    assert zero_hit_usage.cache_hit_rate == 0.0


def test_build_task_panel_rows_projects_run_state_tasks(tmp_path):
    runtime = _runtime(tmp_path)
    assert build_task_panel_rows(runtime) == ()

    runtime.run.state.data["tasks"] = {
        "seq": 2,
        "items": {
            "1": {"id": "1", "status": "completed", "subject": "A", "extra": "ignored"},
            "2": {"id": "2", "status": "in_progress", "subject": "B"},
        },
    }
    rows = build_task_panel_rows(runtime)
    assert [(r.id, r.status, r.subject) for r in rows] == [
        ("1", "completed", "A"),
        ("2", "in_progress", "B"),
    ]


def test_build_shell_task_rows_projects_the_pure_peek_snapshot(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    asked_for: list[str] = []

    def fake_running_task_rows(run_id):
        asked_for.append(run_id)
        return (BackgroundTaskRow(task_id="s1", command="npm run dev", elapsed_seconds=12.5, explanation="dev server"),)

    monkeypatch.setattr(shell_background, "running_task_rows", fake_running_task_rows)

    rows = build_shell_task_rows(runtime)

    # Scoped to the live run, read fresh (the run object is replaced on resume).
    assert asked_for == [runtime.run.id]
    assert rows == (ShellTaskRow(task_id="s1", command="npm run dev", elapsed_seconds=12.5, explanation="dev server"),)


def test_build_shell_task_detail_projects_the_output_tail_peek(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    asked_for: list[tuple[str, str]] = []

    def fake_peek(run_id, task_id):
        asked_for.append((run_id, task_id))
        if task_id != "s1":
            return None
        return BackgroundTaskPeek(
            task_id="s1", command="npm test", elapsed_seconds=4.0, lines=("ok",), exit_code=0, explanation="tests"
        )

    monkeypatch.setattr(shell_background, "peek_task_output_tail", fake_peek)

    assert build_shell_task_detail(runtime, "s1") == ShellTaskDetail(
        task_id="s1", command="npm test", elapsed_seconds=4.0, lines=("ok",), exit_code=0, explanation="tests"
    )
    assert build_shell_task_detail(runtime, "gone") is None
    assert asked_for == [(runtime.run.id, "s1"), (runtime.run.id, "gone")]


def test_build_subagent_panel_rows_projects_registry_rows(tmp_path):
    runtime = _runtime(tmp_path)

    class _Registry:
        def rows_for_display(self):
            return (
                SubagentTaskRow(
                    task_id="a1",
                    status="running",
                    task_brief="recon",
                    latest_action="read austere/app/views.py",
                    elapsed_seconds=3.0,
                    tool_calls=2,
                    recent_actions=("spawned: recon", "read austere/app/views.py"),
                ),
            )

    runtime.resources.subagent_registry = _Registry()

    assert build_subagent_panel_rows(runtime) == (
        SubagentPanelRow(
            task_id="a1",
            status="running",
            task_brief="recon",
            latest_action="read austere/app/views.py",
            elapsed_seconds=3.0,
            tool_calls=2,
            recent_actions=("spawned: recon", "read austere/app/views.py"),
        ),
    )


def test_build_subagent_panel_rows_is_empty_without_a_registry(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.resources.subagent_registry = None

    assert build_subagent_panel_rows(runtime) == ()


def test_build_resume_hint_projects_persisted_run_as_raw_argv(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.id = "run-hint"
    runtime.options.resume_command_base = ("austere", "--run-store-path", str(tmp_path / "runs"))

    hint = build_resume_hint(runtime)

    assert hint.resumable is True
    assert hint.run_id == "run-hint"
    # Raw argv, not a quoted command line — quoting is the frontend's call.
    assert hint.command_argv == (
        "austere",
        "--run-store-path",
        str(tmp_path / "runs"),
        "--resume",
        "run-hint",
    )


def test_build_resume_hint_reports_memory_only_run_as_unresumable(tmp_path):
    runtime = _runtime(tmp_path)
    runtime.run.id = "run-mem"
    runtime.resources.run_store = InMemoryRunStore()

    hint = build_resume_hint(runtime)

    assert hint.resumable is False
    assert hint.run_id == "run-mem"
    # No half-usable command for a run that cannot come back.
    assert hint.command_argv == ()


def test_stats_last_reported_prompt_tokens_skips_unreported_usage(tmp_path):
    runtime = _runtime(tmp_path)
    for index, usage in enumerate((Usage(prompt_tokens=31, total_tokens=42), Usage())):
        runtime.run.state.steps.append(
            Step(
                id=f"step_{index}",
                node_id="llm",
                inputs=ContextWindow(estimated_tokens=75 + index),
                output=StepOutput(text="ok"),
                usage=usage,
            )
        )

    stats = build_stats_view(runtime)

    assert stats.last_reported_prompt_tokens == 31
    # 配对的估算也来自同一个 step_0,不是最新 step 的 76。
    assert stats.last_prompt_estimated_tokens == 75


def test_stats_pairing_skips_compact_step_usage(tmp_path):
    # compact/summarize step 的 usage 可能是纠正重试两次请求的合计,inputs 是
    # 缺少临时追加任务——配对与校准锚点同源,只认 llm step。
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_llm",
            node_id="llm",
            inputs=ContextWindow(estimated_tokens=75),
            output=StepOutput(text="ok"),
            usage=Usage(prompt_tokens=31, total_tokens=42),
        )
    )
    runtime.run.state.steps.append(
        Step(
            id="step_compact",
            node_id="compact",
            inputs=ContextWindow(estimated_tokens=999),
            output=StepOutput(text="<summary>s</summary>"),
            usage=Usage(prompt_tokens=500, total_tokens=600),
        )
    )

    stats = build_stats_view(runtime)

    assert stats.last_reported_prompt_tokens == 31
    assert stats.last_prompt_estimated_tokens == 75


def test_stats_pairs_prompt_tokens_with_same_step_estimate(tmp_path):
    # react 每轮最后都会过 gate:最新 context 估算(gate)与最近 usage(llm)
    # 天然错开一个 step。context_tokens 仍取当前投影,但与 usage 并列的估算
    # 必须取自同一个 llm step,否则两个数字没有可比性。
    runtime = _runtime(tmp_path)
    runtime.run.state.steps.append(
        Step(
            id="step_llm",
            node_id="llm",
            inputs=ContextWindow(estimated_tokens=75),
            output=StepOutput(text="ok"),
            usage=Usage(prompt_tokens=31, total_tokens=42),
        )
    )
    runtime.run.state.steps.append(
        Step(
            id="step_gate",
            node_id="gate",
            inputs=ContextWindow(estimated_tokens=100),
            output=StepOutput(text="ok"),
            usage=None,
        )
    )

    stats = build_stats_view(runtime)

    assert stats.context_tokens == 100
    assert stats.last_reported_prompt_tokens == 31
    assert stats.last_prompt_estimated_tokens == 75

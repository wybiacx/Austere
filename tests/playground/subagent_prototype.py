"""子 agent 一次性原型：A/B 对比脚本（设计悬案的探针，用后即弃）。

同一个仓库探查任务跑两遍：
  - solo:     主 agent 用正常第一方工具面自己做；
  - delegate: 注入 spawn_explorer 工具，指示主 agent 把探查整体委托给只读子 agent
              （子 agent = austere.ask 复用完整 headless runtime）。

打印两侧的 context 大小 / token / 耗时 / 答案对比，回答 doc/subagent_design.md
搁置的三个问题：隔离收益是否成立、成本是否可接受、回流结论是否可直接使用。

用法：
    uv run python -m tests.playground.subagent_prototype [--mode solo|delegate|both]
        [--task "..."] [--provider X --model Y] [--sub-provider X --sub-model Y]
        [--max-steps N] [--sub-max-steps N]

需要 provider API key（仓库根 .env 或环境变量），同 CLI。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

from austere import ask  # noqa: E402
from austere.api.results import result_from_run  # noqa: E402
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime  # noqa: E402
from austere.app.runners import run_react_v2  # noqa: E402
from austere.app.views import StatsView, build_stats_view  # noqa: E402
from austere.core.runtime.event import Event, EventKind  # noqa: E402
from austere.core.tools.contracts.approval import ToolApprovalResult  # noqa: E402
from austere.core.tools.contracts.provider import RiskLevel, ToolPlanning  # noqa: E402
from austere.core.tools.contracts.result import ToolResult  # noqa: E402
from austere.core.tools.implementations.user_question import AskUserQuestionResult  # noqa: E402
from austere.core.tools.providers.composite import CompositeToolProvider  # noqa: E402
from austere.core.tools.providers.filtered import ToolSelection  # noqa: E402
from austere.core.tools.providers.local import LocalToolProvider  # noqa: E402

DEFAULT_TASK = (
    "找出 Austere 仓库中所有做路径解析/校验/越界检查的位置，"
    "回流 file:line + 一句话职责说明"
)

SHARED_RULES = (
    "\n\n要求：只做只读探索，不修改任何文件。"
    "最终答案给出 file:line 锚点清单，每项附一句话职责说明。"
)

DELEGATE_RULES = (
    "\n\n执行方式（必须遵守）：不要自己调用 read_file/grep/rg/find_files/list_directory "
    "等工具读取仓库。把探索任务完整委托给 spawn_explorer 工具（把任务原文作为 task 参数，"
    "通常一次调用即可），然后仅基于它返回的结论作答。"
    "若返回结果中含有未决问题，原样列在答案末尾，不要猜测。"
)

EXPLORER_SPEC = (
    "你是一个只读探索子 agent，负责替主 agent 阅读仓库并回流结论。\n"
    "边界：只读。你没有写文件、执行命令、联网、向人提问的工具；不要尝试。\n"
    "产出契约：\n"
    "1. 结论列表，每项 = file:line 锚点 + 一句话职责说明（锚点必须来自你实际读到的内容）。\n"
    "2. 回流区：无法确认或存疑的点，作为『未决问题』列在末尾原样回流，禁止猜测补全。\n"
    "3. 输出面向读者是另一个 agent：紧凑、无过程叙述、只留可核查的结论。\n"
    "\n任务：\n"
)


@dataclass
class SubAgentRecord:
    status: str
    answer_chars: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    tool_calls: int
    wall_s: float


@dataclass
class RunReport:
    label: str
    answer: str
    status: str
    stats: StatsView | None
    tool_call_counts: dict[str, int]
    wall_s: float
    sub_records: list[SubAgentRecord] = field(default_factory=list)


class BenchmarkInteractionPort:
    """无人值守端口：拒绝但 continue_graph=True，让主 agent 改道而不是停死。"""

    async def request_tool_approval(self, invocation) -> ToolApprovalResult:
        return ToolApprovalResult(
            approved=False,
            continue_batch=False,
            continue_graph=True,
            feedback=(
                "benchmark 为只读无人值守模式：该工具被拒绝。"
                "请仅使用只读工具（read_file/grep/find_files/list_directory）完成任务。"
            ),
        )

    async def request_user_questions(self, invocation) -> AskUserQuestionResult:
        return AskUserQuestionResult(
            answered=False,
            continue_graph=True,
            feedback="无人值守：没有用户可提问。用你的最佳判断继续，未决点写入最终答案。",
        )


def _short(text: str, limit: int = 160) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def make_event_printer(label: str):
    def on_event(event: Event) -> None:
        kind = event.kind
        payload = event.payload
        if kind == EventKind.TEXT_DELTA:
            print(payload.get("text", ""), end="", flush=True)
        elif kind == EventKind.THINKING_DELTA:
            print(f"\x1b[2m{payload.get('text', '')}\x1b[0m", end="", flush=True)
        elif kind == EventKind.TOOL_CALL_STARTED:
            name = payload.get("name", "")
            args = _short(str(payload.get("arguments", {})))
            print(f"\n[{label}][tool] {name}({args})")
        elif kind == EventKind.TOOL_CALL_COMPLETED:
            status = payload.get("status", "")
            print(f"[{label}][tool done] {status} {_short(payload.get('text', '') or '')}")
        elif kind == EventKind.TOOL_DENIED:
            print(f"\n[{label}][tool denied] {payload.get('name', '')}")
        elif kind == EventKind.NODE_FAILED:
            print(f"\n[{label}][node failed] {_short(str(payload), 400)}")

    return on_event


def make_spawn_explorer_provider(args, records: list[SubAgentRecord]) -> LocalToolProvider:
    sub_provider = args.sub_provider or args.provider
    # 显式指定了 --sub-provider 时不沿用主侧 --model（模型别名跨 provider 无意义）
    sub_model = args.sub_model or (args.model if args.sub_provider is None else None)

    async def spawn_explorer(task: str) -> ToolResult:
        t0 = time.perf_counter()
        try:
            result = await ask(
                EXPLORER_SPEC + task,
                workspace=REPO_ROOT,
                provider=sub_provider,
                model=sub_model,
                tool_selection=ToolSelection(
                    allow_risks=frozenset({RiskLevel.SAFE, RiskLevel.READS_FS})
                ),
                run_store="memory",
                approval="manual",
                max_steps=args.sub_max_steps,
            )
        except Exception as exc:
            records.append(SubAgentRecord("error", 0, 0, 0, 0, 0, time.perf_counter() - t0))
            return ToolResult(status="error", text=f"explorer failed: {type(exc).__name__}: {exc}")
        records.append(
            SubAgentRecord(
                status=result.status,
                answer_chars=len(result.answer),
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
                total_tokens=result.usage.total_tokens,
                tool_calls=len(result.tool_calls),
                wall_s=time.perf_counter() - t0,
            )
        )
        if not result.answer:
            return ToolResult(
                status="error",
                text=f"explorer returned no final answer (status={result.status})",
            )
        return ToolResult(status="ok", text=result.answer)

    provider = LocalToolProvider(provider_name="subagent_prototype")
    provider.register(
        "spawn_explorer",
        description=(
            "派生一个只读探索子 agent 阅读本仓库并回流结论。传入完整任务描述；"
            "返回结论清单（file:line + 职责说明）与未决问题。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "完整的探索任务描述"},
            },
            "required": ["task"],
        },
        func=spawn_explorer,
        risk=RiskLevel.READS_FS,
        planning=ToolPlanning(available=False),
    )
    return provider


def inject_spawn_explorer(runtime, provider: LocalToolProvider) -> None:
    composite = runtime.provider
    assert isinstance(composite, CompositeToolProvider), (
        "expected bare CompositeToolProvider (tool_selection must be None); got "
        + type(composite).__name__
    )
    assert "spawn_explorer" not in composite._tool_map
    composite.providers.append(provider)
    composite._tool_map["spawn_explorer"] = provider


async def run_once(label: str, prompt: str, args, *, inject: bool) -> RunReport:
    runtime = build_headless_runtime(
        HeadlessRuntimeConfig(
            provider=args.provider,
            model=args.model,
            workspace=REPO_ROOT,
            tool_mode="host",
            approval="manual",
            run_store="memory",
            max_steps=args.max_steps,
        )
    )
    port = BenchmarkInteractionPort()
    await runtime.start(approval_callback=port.request_tool_approval)
    sub_records: list[SubAgentRecord] = []
    if inject:
        inject_spawn_explorer(runtime, make_spawn_explorer_provider(args, sub_records))

    print(f"\n================ [{label}] run started ================")
    status, answer, tool_counts = "exception", "", {}
    t0 = time.perf_counter()
    try:
        run = await run_react_v2(
            runtime, prompt, on_event=make_event_printer(label), interactions=port
        )
        sdk = result_from_run(run)
        status, answer = sdk.status, sdk.answer
        tool_counts = dict(Counter(call.name for call in sdk.tool_calls))
    except Exception as exc:
        status = f"exception: {type(exc).__name__}: {exc}"
    wall = time.perf_counter() - t0
    stats = build_stats_view(runtime)
    await runtime.close()
    print(f"\n================ [{label}] run finished ({wall:.1f}s) ================")
    return RunReport(label, answer, status, stats, tool_counts, wall, sub_records)


def _print_run_section(report: RunReport) -> None:
    print(f"\n== RUN {report.label} ==")
    print(f"status: {report.status} | wall: {report.wall_s:.1f}s")
    stats = report.stats
    if stats is not None:
        print(f"steps: {stats.steps} {stats.steps_by_node}")
        print(f"tool calls: {report.tool_call_counts or '(none)'}")
        print(
            f"main tokens: total={stats.total_tokens} "
            f"last_reported_prompt={stats.last_reported_prompt_tokens} "
            f"context_est={stats.context_tokens}"
        )
        rate = f"{stats.cache_hit_rate:.0%}" if stats.cache_hit_rate is not None else "n/a"
        print(
            f"cache: hit={stats.cache_hit_tokens} miss={stats.cache_miss_tokens} "
            f"write={stats.cache_write_tokens} hit_rate={rate}"
        )
    for i, sub in enumerate(report.sub_records, 1):
        print(
            f"sub-agent #{i}: status={sub.status} tokens P/C/T="
            f"{sub.prompt_tokens}/{sub.completion_tokens}/{sub.total_tokens} "
            f"tool_calls={sub.tool_calls} answer_chars={sub.answer_chars} "
            f"wall={sub.wall_s:.1f}s"
        )
    if report.sub_records and stats is not None:
        combined = stats.total_tokens + sum(s.total_tokens for s in report.sub_records)
        print(f"COMBINED tokens (main + sub): {combined}")


def print_report(reports: list[RunReport]) -> None:
    print("\n" + "=" * 60)
    print("REPORT")
    print("=" * 60)
    for report in reports:
        _print_run_section(report)

    by_label = {r.label: r for r in reports}
    solo, delegate = by_label.get("solo"), by_label.get("delegate")
    if solo and delegate and solo.stats and delegate.stats:
        print("\n== DELTA (solo -> delegate) ==")
        s_ctx = solo.stats.last_reported_prompt_tokens or 0
        d_ctx = delegate.stats.last_reported_prompt_tokens or 0
        if s_ctx:
            print(
                f"main context (last_reported_prompt): {s_ctx} -> {d_ctx} "
                f"(saved {s_ctx - d_ctx}, {(s_ctx - d_ctx) / s_ctx:.0%})"
            )
        print(
            f"main context est (next turn): "
            f"{solo.stats.context_tokens} -> {delegate.stats.context_tokens}"
        )
        d_combined = delegate.stats.total_tokens + sum(
            s.total_tokens for s in delegate.sub_records
        )
        print(
            f"total tokens: solo={solo.stats.total_tokens} "
            f"delegate_combined={d_combined} "
            f"(overhead x{d_combined / solo.stats.total_tokens:.2f})"
            if solo.stats.total_tokens
            else "total tokens: solo=0 (?)"
        )
        sub_wall = sum(s.wall_s for s in delegate.sub_records)
        print(
            f"wall: solo={solo.wall_s:.1f}s delegate={delegate.wall_s:.1f}s "
            f"(sub share {sub_wall:.1f}s)"
        )
        print(
            "note: 同进程连跑两轮时 provider prompt cache 可能压低第二轮成本，"
            "看 cache 列；需要干净成本数字用 --mode solo / --mode delegate 分进程跑。"
        )

    for report in reports:
        print(f"\n== ANSWER ({report.label}) ==")
        print(report.answer or "(no answer)")


def solo_prompt(task: str) -> str:
    return task + SHARED_RULES


def delegate_prompt(task: str) -> str:
    return task + SHARED_RULES + DELEGATE_RULES


async def _amain(args) -> None:
    reports: list[RunReport] = []
    if args.mode in ("solo", "both"):
        reports.append(await run_once("solo", solo_prompt(args.task), args, inject=False))
    if args.mode in ("delegate", "both"):
        reports.append(await run_once("delegate", delegate_prompt(args.task), args, inject=True))
    print_report(reports)


def main() -> None:
    parser = argparse.ArgumentParser(description="子 agent A/B 对比原型（一次性）")
    parser.add_argument("--task", default=DEFAULT_TASK)
    parser.add_argument("--mode", default="both", choices=["solo", "delegate", "both"])
    parser.add_argument("--provider", default=None, help="主 agent provider（缺省跟 setting.json active）")
    parser.add_argument("--model", default=None, help="主 agent model")
    parser.add_argument("--sub-provider", default=None, help="子 agent provider（缺省跟主侧）")
    parser.add_argument("--sub-model", default=None, help="子 agent model")
    parser.add_argument("--max-steps", type=int, default=None, help="缺省不限（跟运行时默认）")
    parser.add_argument("--sub-max-steps", type=int, default=None, help="缺省不限（跟运行时默认）")
    args = parser.parse_args()
    load_dotenv(dotenv_path=REPO_ROOT / ".env", override=True)
    asyncio.run(_amain(args))


if __name__ == "__main__":
    main()

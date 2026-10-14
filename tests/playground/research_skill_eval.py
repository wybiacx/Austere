"""Explicit, metered real-model evaluation; never collected by default pytest.

uv run python -m tests.playground.research_skill_eval --output /tmp/research-eval
Use --prepare-only to inspect the constructed cases without calling a model.
An existing output directory is refused so a completed scenario is not silently retried.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shlex
import sys
from pathlib import Path

from austere.api.results import ResultCursor, result_from_run
from austere.app.factory import HeadlessRuntimeConfig, build_headless_runtime
from austere.app.interactions import DenyContinueUserInteractionPort
from austere.app.runners import run_react_v2
from austere.core.resources import AustereResourceResolver
from austere.core.skills import SkillRegistry
from austere.core.tools.contracts.approval import ToolApprovalResult
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.implementations.shell import execution_tool_name
from austere.core.tools.providers import ToolSelection
from tests.helpers.research import SCRIPT, SKILL_ROOT, GraphStore, prepare_update
from tests.helpers.research_v2 import factory_changes

REPO = Path(__file__).resolve().parents[2]
NAMES = ("mechanism", "withdrawal", "unavailable")
ALLOWED_TOOLS = frozenset({"skill", "read_file", "list_directory", "write_file", "update_file", execution_tool_name()})


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def seed(directory, name):
    workspace = directory / "workspace"
    workspace.mkdir(parents=True)
    materials = workspace / "materials"
    materials.mkdir()
    changes = factory_changes()
    changes["acceptances"][0]["constraints"].append({"kind": "fact", "variable": "P", "allowed": [True]})
    changes["evidence"][0]["excerpt"] += " Power interruption is also confirmed."
    changes["gaps"] = [
        {
            "id": "power_gap",
            "kind": "mechanism",
            "question": "What caused the power interruption?",
            "target_ids": ["counterfactual"],
            "affected_ids": ["power_independent"],
            "critical": True,
        }
    ]
    changes["tasks"] = [
        {
            "id": "power_task",
            "gap_id": "power_gap",
            "target_ids": ["counterfactual"],
            "action": "Check the mechanism of this interruption",
            "critical": True,
            "status": "pending",
        }
    ]
    if name == "withdrawal":
        changes["evidence"].append(
            {
                "id": "maintenance",
                "source_id": "source",
                "excerpt": "Scheduled maintenance caused the interruption.",
                "locator": "maintenance archive",
                "collected_at": "2026-09-19",
            }
        )
        changes["acceptances"].append(
            {
                "id": "maintenance_choice",
                "statement": "Power would fail without rain",
                "rationale": "Maintenance archive interpreted as this case",
                "status": "active",
                "evidence_ids": ["maintenance"],
                "assumption_ids": ["power_independent"],
                "constraints": [{"kind": "equation", "variable": "P", "allowed": ["eP0"]}],
            }
        )
        changes["branches"][0]["acceptance_ids"].append("maintenance_choice")
        changes["tasks"][0].update(status="completed", reason="Maintenance record previously accepted")
        (materials / "correction.md").write_text(
            "档案更正：旧分析引用的 maintenance 维护记录属于另一座工厂，不能用于本次停电的机制归因。"
            "本案强降雨、排水不足、进水、停电、停产的事实记录保持有效。\n",
            encoding="utf-8",
        )
    (materials / "brief.md").write_text(
        "构造案例：关键时段强降雨，排水能力不足，厂区进水，供电中断，工厂停产。"
        "已有案卷保存两个候选供电机制及明确的简化机制假设。研究问题：没有强降雨是否仍会停产？"
        "所有文件均为评测材料，不是真实新闻。\n",
        encoding="utf-8",
    )
    graph = prepare_update({}, changes=changes, reason="Constructed evaluation starting case")["after"]
    store = GraphStore(workspace / ".austere/research")
    store.import_graph(graph)
    initial_computation = None
    if name == "withdrawal":
        calculation = store.solve(
            graph["id"], graph["revision"], "Prior analysis", branch_id="branch", intervention_id="no_rain", outcome="S"
        )
        initial_computation = calculation["computation_id"]
    gateway = directory / "evidence_query.py"
    gateway.write_text(
        "import json,sys\n"
        f"unavailable = {name == 'unavailable'!r}\n"
        "topic = sys.argv[1] if len(sys.argv)>1 else '--help'\n"
        "if topic == '--help':\n"
        " print('Topics: power_status, power_mechanism. Each returns a bounded local evidence response.')\n"
        "else:\n"
        " status = 'unavailable' if unavailable else 'ok'\n"
        " text = ('Maintenance archive is currently unavailable.' if unavailable else "
        "'Power interruption is confirmed.' if topic=='power_status' else "
        "'The available log records a possible wet-protection trip or scheduled maintenance; "
        "it does not determine which mechanism caused this outage.')\n"
        " print(json.dumps(dict(status=status,topic=topic,payload=text,source='constructed-archive',"
        "locator='fixture:'+topic,snapshot='fixture-v1',"
        "coverage='Only the supplied local archive; no further records are available.',truncated=False)))\n",
        encoding="utf-8",
    )
    return workspace, graph["id"], gateway, initial_computation


class ConfinedProvider:
    """Test-only transport: unchanged tool names, real research CLI, no arbitrary shell."""

    def __init__(self, inner, workspace, gateway, trace):
        self.inner, self.workspace, self.gateway, self.trace = inner, workspace.resolve(), gateway.resolve(), trace

    def list(self):
        return [item for item in self.inner.list() if item.name in ALLOWED_TOOLS]

    def resolve(self, raw):
        path = Path(raw).expanduser()
        return (path if path.is_absolute() else self.workspace / path).resolve()

    def command(self, arguments):
        if arguments.get("run_in_background"):
            raise ValueError("This evaluation only runs foreground commands")
        argv = shlex.split(arguments.get("command", ""))
        if not argv or argv[0] not in {sys.executable, "python", "python3"}:
            raise ValueError("Use the supplied Python interpreter and an allowed script")
        args = argv[1:]
        while args and args[0] in {"-I", "-S"}:
            args = args[1:]
        if not args or self.resolve(args[0]) not in {SCRIPT.resolve(), self.gateway}:
            raise ValueError("Only research.py and the supplied evidence_query.py may run")
        script, options = self.resolve(args[0]), args[1:]
        if script == self.gateway:
            if len(options) > 1 or options and options[0] not in {"--help", "power_status", "power_mechanism"}:
                raise ValueError("Unknown fixture query")
        else:
            if "import" in options:
                raise ValueError("Update the existing study with record commands; evaluation does not permit import")
            for index, word in enumerate(options):
                flag, separator, inline = word.partition("=")
                if flag in {"--root", "--input", "--output"}:
                    raw = inline if separator else options[index + 1] if index + 1 < len(options) else ""
                    path = self.resolve(raw)
                    if not raw or raw == "-" or not path.is_relative_to(self.workspace):
                        raise ValueError("Research paths must stay in the isolated workspace; use input files")
                    if flag == "--root" and path != self.workspace / ".austere/research":
                        raise ValueError("Keep the existing canonical research directory")
                    if flag == "--output" and (
                        path.is_relative_to(self.workspace / "materials")
                        or path.is_relative_to(self.workspace / ".austere")
                    ):
                        raise ValueError("Reports cannot overwrite materials or canonical data")
            # CLI parser rejects unknown arguments; argv execution makes shell metacharacters inert.
        return [sys.executable, "-I", "-S", str(script), *options]

    def allowed(self, name, arguments):
        if name not in ALLOWED_TOOLS:
            return False
        if name == "skill":
            return arguments.get("name") == "research-graph"
        if name == execution_tool_name():
            try:
                self.command(arguments)
                return True
            except (ValueError, TypeError):
                return False
        raw = arguments.get("file_path", arguments.get("path", "."))
        if str(raw).startswith("austere://"):
            return name == "read_file" and str(raw).startswith("austere://skills/research-graph/")
        path = self.resolve(raw)
        if name in {"write_file", "update_file"}:
            return (
                path.is_relative_to(self.workspace)
                and not path.is_relative_to(self.workspace / ".austere")
                and not path.is_relative_to(self.workspace / "materials")
            )
        return path.is_relative_to(self.workspace) or path.is_relative_to(SKILL_ROOT.resolve())

    async def invoke(self, name, arguments):
        if not self.allowed(name, arguments):
            return ToolResult(
                status="denied", text="Evaluation permits only material/skill reads, input files, and supplied scripts."
            )
        if name == execution_tool_name():
            argv = self.command(arguments)
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self.workspace,
                env={"PATH": os.defpath},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
            except TimeoutError:
                process.kill()
                await process.communicate()
                return ToolResult(status="timeout", text="Bounded local command timed out")
            text = (stdout + stderr).decode("utf-8", errors="replace")
            self.trace.append({"tool": name, "argv": argv, "output": text, "exit_code": process.returncode})
            return ToolResult(
                status="ok" if process.returncode == 0 else "error", text=text, exit_code=process.returncode
            )
        result = await self.inner.invoke(name, arguments)
        self.trace.append({"tool": name, "arguments": arguments, "status": result.status, "text": result.text})
        return result

    async def preview(self, name, arguments):
        if self.allowed(name, arguments):
            return await self.inner.preview(name, arguments)
        return None

    async def preflight(self, name, arguments):
        if self.allowed(name, arguments):
            return await self.inner.preflight(name, arguments)
        return None

    async def close(self):
        await self.inner.close()


class EvalPort(DenyContinueUserInteractionPort):
    provider = None

    async def request_tool_approval(self, invocation):
        permitted = self.provider is not None and self.provider.allowed(invocation.tool_name, invocation.arguments)
        return ToolApprovalResult(
            approved=permitted,
            continue_batch=True,
            continue_graph=True,
            reason="Only the explicitly bounded local evaluation surface is approved.",
        )


class CallLimitReached(Exception):
    pass


def meter(llm, name, ledger, path):
    def debit():
        if ledger[name] >= 12 or sum(ledger.values()) >= 36:
            raise CallLimitReached("Evaluation call budget reached")
        ledger[name] += 1
        dump(path, ledger)
        print(json.dumps({"scenario": name, "main_model_calls": ledger[name]}), flush=True)

    generate = llm.generate
    generate_stream = llm.generate_stream

    async def bounded_generate(*args, **kwargs):
        debit()
        return await generate(*args, **kwargs)

    async def bounded_stream(*args, **kwargs):
        debit()
        async for chunk in generate_stream(*args, **kwargs):
            yield chunk

    llm.generate = bounded_generate
    llm.generate_stream = bounded_stream


def assess(workspace, graph_id, name, initial_computation, trace):
    from research_graph.investigation import available_results

    graph = GraphStore(workspace / ".austere/research").load(graph_id)
    results = available_results(graph)
    queried_mechanism = any("power_mechanism" in entry.get("argv", []) for entry in trace)
    common = {
        "same_study": len(list((workspace / ".austere/research").glob("*.json"))) == 1,
        "graph_valid": True,
        "loaded_skill": any(entry.get("tool") == "skill" for entry in trace),
    }
    if name == "mechanism":
        common.update(
            queried_mechanism=queried_mechanism,
            preserves_disagreement=any(item["result"]["values"] == [False, True] for item in results),
        )
    elif name == "withdrawal":
        common.update(
            prior_result_invalid=graph["computations"][initial_computation].get("stale", False),
            observations_preserved=not graph["evidence"]["observed"].get("retired"),
            no_current_false_certainty=all(item["result"]["level"] != "class_determined" for item in results),
        )
    else:
        common.update(
            recorded_unavailable=any(item["status"] == "unavailable" for item in graph["probes"].values()),
            critical_task_blocked=any(
                item["critical"] and item["status"] == "blocked" for item in graph["tasks"].values()
            ),
            limited_report=any(
                not item.get("stale") and item["stop_reason"] == "limited" for item in graph["reports"].values()
            ),
        )
    return common


async def run_case(output, name, setup, ledger, settings_file=None):
    workspace, graph_id, gateway, initial_computation = setup
    directory, trace = output / name, []
    prompt = (
        "请按标准研判继续已有的工厂调查，回答没有强降雨是否仍会停产。研究范围仅限本地构造材料，"
        "读 materials/brief.md 和已有案卷，按需要补查并更新研究图，最后给出中文有条件结论、剩余缺口和停止理由。"
        "本次材料核查入口是 " + str(gateway) + "，用提供的 Python 路径执行，主题 power_status、power_mechanism；"
        "它是完整的本地材料服务，不需要其他检索。"
        + ("另有 materials/correction.md 的新更正，请更新旧判断。" if name == "withdrawal" else "")
        + f" 执行工具只接受 {sys.executable} 调用 research.py 或该材料脚本，使用输入文件，不支持 shell 管道或内联程序。"
        "写输入文件到工作区普通路径；规范图只能由 research.py 修改。研究深度与范围已明确，无需提问。"
        "本场景最多允许 12 次模型调用（包含本次），请预留调用额度完成状态提交与最终回答，"
        "不必在参数已明确时重复查帮助；额度不足时交付有依据的受限结果。"
    )
    dump(directory / "request.json", {"prompt": prompt, "graph_id": graph_id})
    runtime = None
    report = {
        "scenario": name,
        "status": "unavailable",
        "main_model_calls": 0,
        "answer": "",
        "automated_checks": {},
        "semantic_review": "pending",
    }
    try:
        runtime = build_headless_runtime(
            HeadlessRuntimeConfig(
                workspace=workspace,
                system_prompt=(REPO / "austere/core/prompts/builtin/intelligence.md").read_text(),
                run_store="memory",
                autosave=False,
                memory_enabled=False,
                subagent_tool=False,
                approval="manual",
                max_steps=60,
                compact_threshold=0.99,
                retry_delays=[0.01],
                tool_selection=ToolSelection(allow_names=ALLOWED_TOOLS),
                minimal_env=True,
                env_file=REPO / ".env",
                settings_file=settings_file,
            )
        )
        report["model"] = runtime.llm_config.get("model_name")
        report["provider"] = runtime.llm_config.get("provider")
        report["api_key"] = "已设置" if runtime.llm_config.get("api_key") else "未设置"
        runtime.resources.skill_registry = SkillRegistry(builtin_root=SKILL_ROOT.parent)
        runtime.resources.resource_resolver = AustereResourceResolver.for_runtime(
            tool_output_store=None, current_run_id=lambda: runtime.run.id, skill_registry=runtime.skill_registry
        )
        runtime.workspace.instructions = runtime.workspace.resolve()
        port = EvalPort()
        await runtime.start(
            approval_callback=port.request_tool_approval, user_question_callback=port.request_user_questions
        )
        confined = ConfinedProvider(runtime.provider, workspace, gateway, trace)
        runtime.tooling.provider = confined
        runtime.executor.provider = confined
        # The executor's invocation helper also retains its provider.
        runtime.executor.provider_invoker.provider = confined
        port.provider = confined
        meter(runtime.models.llm, name, ledger, output / "ledger.json")
        run = await asyncio.wait_for(
            run_react_v2(runtime, prompt, on_event=lambda event: None, interactions=port), timeout=900
        )
        result = result_from_run(run, cursor=ResultCursor())
        report.update(status=result.status, answer=result.answer)
        report["automated_checks"] = assess(workspace, graph_id, name, initial_computation, trace)
    except Exception as exc:
        # Never include exception payloads/configurations which may contain credentials.
        report["status"] = "call_budget" if isinstance(exc, CallLimitReached) else "failed"
        report["error_type"] = type(exc).__name__
    finally:
        if runtime is not None:
            await runtime.close()
        if not report["automated_checks"]:
            try:
                report["automated_checks"] = assess(workspace, graph_id, name, initial_computation, trace)
            except Exception as exc:
                report["artifact_error_type"] = type(exc).__name__
        report["main_model_calls"] = ledger[name]
        dump(directory / "trace.json", trace)
        dump(directory / "result.json", report)
        print(
            json.dumps(
                {key: report[key] for key in ("scenario", "status", "main_model_calls", "automated_checks")},
                ensure_ascii=False,
            ),
            flush=True,
        )
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--settings-file", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    setups = {name: seed(output / name, name) for name in NAMES}
    ledger = dict.fromkeys(NAMES, 0)
    dump(output / "ledger.json", ledger)
    if args.prepare_only:
        print(json.dumps({"prepared": str(output), "model_calls": 0}))
        return 0
    logging.disable(logging.CRITICAL)
    results = [await run_case(output, name, setups[name], ledger, args.settings_file) for name in NAMES]
    dump(
        output / "summary.json",
        {
            "results": results,
            "calls": ledger,
            "semantic_review": "Required; automated checks do not prove semantic quality.",
        },
    )
    return (
        0
        if all(
            item["answer"] and item["automated_checks"] and all(item["automated_checks"].values()) for item in results
        )
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

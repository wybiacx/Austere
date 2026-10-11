from __future__ import annotations

import argparse
import asyncio
import importlib
import io
import json
import sys
from contextlib import redirect_stdout
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch


def main() -> int:
    parser = argparse.ArgumentParser(description="Check an installed Austere wheel without model API calls.")
    parser.add_argument("--pure-python", action="store_true", help="Require Python modules instead of extensions.")
    args = parser.parse_args()
    try:
        _check_installation(pure_python=args.pure_python)
        model_selection = importlib.import_module("austere.app.model_selection")
        tool_output = importlib.import_module("austere.tui.stream.tool_output")
        _check_model_selection(model_selection)
        _check_tool_output(tool_output)
        _check_transcript(importlib.import_module("austere.tui.transcript.viewport"))
        _check_recovery(importlib.import_module("austere.app.runtime.recovery"))
        _check_history_metadata(importlib.import_module("austere.core.context.history_metadata"))
        _check_prompt_presets(importlib.import_module("austere.app.config"))
        asyncio.run(_check_llm_clients())
        asyncio.run(_check_mcp_client())
        asyncio.run(_check_research())
        asyncio.run(_check_chrome_screenshot())
    except Exception as exc:
        print(f"wheel runtime check failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(
        "wheel runtime checks passed (model selection, tool output, transcript, recovery, "
        "history metadata, prompt presets, LLM clients and streams, MCP stdio, research graphs, Chrome skill)"
    )
    return 0


def _check_installation(*, pure_python: bool) -> None:
    installed = distribution("austere")
    direct_url = json.loads(installed.read_text("direct_url.json") or "{}")
    _require(
        installed.read_text("WHEEL") is not None and not direct_url.get("dir_info", {}).get("editable"),
        "runtime check requires a non-editable installed wheel",
    )
    package_root = Path(installed.locate_file("austere")).resolve()
    for name in (
        "austere.app.model_selection",
        "austere.app.config",
        "austere.app.runtime.recovery",
        "austere.tui.stream.tool_output",
        "austere.tui.transcript.viewport",
        "austere.tui.transcript.model",
        "austere.tui.transcript.detail_layout",
        "austere.core.context.history_metadata",
        "austere.core.prompts.presets",
        "austere.core.llm.anthropic_messages",
        "austere.core.llm.chat_completions_compatible",
        "austere.core.llm.openai_responses",
        "austere.core.llm.retry",
        "austere.core.tools.providers.mcp",
    ):
        module = importlib.import_module(name) if pure_python else _compiled_module(name)
        origin = Path(module.__file__ or "").resolve()
        _require(origin.is_relative_to(package_root), f"{name} was not loaded from the installed wheel")
        if pure_python:
            _require(origin.suffix == ".py", f"expected a Python module for {name}, loaded {origin}")


def _compiled_module(name: str) -> ModuleType:
    module = importlib.import_module(name)
    origin = module.__file__ or ""
    # Running from the checkout must not silently validate Python instead of the wheel.
    if not any(origin.endswith(suffix) for suffix in EXTENSION_SUFFIXES):
        raise RuntimeError(f"expected a compiled extension for {name}, loaded {origin!r}")
    return module


def _check_model_selection(module: ModuleType) -> None:
    from austere.app.settings_file import ModelEntry, ProviderEntry, Settings

    flash = ModelEntry(alias="flash", model_name="deepseek-v4-flash")
    settings = Settings(
        providers={
            "primary": ProviderEntry(
                alias="primary",
                type="chat_completions",
                models={
                    "flash": flash,
                    "disabled": ModelEntry(alias="disabled", model_name="hidden", enabled=False),
                },
            ),
            "secondary": ProviderEntry(
                alias="secondary",
                type="chat_completions",
                models={"pro": ModelEntry(alias="pro", model_name="deepseek-v4-pro")},
            ),
            "disabled": ProviderEntry(
                alias="disabled", type="chat_completions", enabled=False, models={"flash": flash}
            ),
        }
    )
    expected = (
        module.ModelChoice("primary", "flash", "deepseek-v4-flash"),
        module.ModelChoice("secondary", "pro", "deepseek-v4-pro"),
    )
    configured = module.ModelSelection(settings=settings, provider="primary", model="flash")
    _require(configured.current == expected[0], "configured initial model changed")
    _require(configured.candidates() == expected, "configured candidates or disabled-entry filtering changed")

    builtin = module.ModelSelection(settings=settings, provider="deepseek", model="deepseek-v4-flash")
    builtin_choice = module.ModelChoice("deepseek", "deepseek-v4-flash", "deepseek-v4-flash")
    _require(builtin.current == builtin_choice, "built-in selection with settings changed")
    _require(
        builtin.candidates() == (*expected, builtin_choice), "built-in selection was lost from configured candidates"
    )

    no_file = module.ModelSelection(settings=None, provider="deepseek", model="deepseek-v4-flash")
    _require(no_file.current == builtin_choice, "built-in selection without settings changed")
    _require(builtin_choice in no_file.candidates(), "built-in selection was lost without settings")


def _check_tool_output(module: ModuleType) -> None:
    from rich.text import Text

    for latest in (False, True):
        for ok in (False, True):
            head = module._tool_output_head("bash", latest=latest, ok=ok, status="error", extra="runtime-check")
            _require(isinstance(head, Text), "tool output header is not Text")
            text = head.plain
            _require("Bash" in text and "output" in text, "tool output header lost its label")
            _require(("latest 4 lines" in text) == latest, "tool output header lost its latest-lines label")
            _require(("error" in text) == (not ok), "tool output header lost its failure status")
            _require("runtime-check" in text, "tool output header lost its extra information")


def _check_transcript(module: ModuleType) -> None:
    model = importlib.import_module("austere.tui.transcript.model")
    detail = importlib.import_module("austere.tui.transcript.detail_layout")
    store = model.TranscriptStore()
    block_id = store.append(("summary",), {})
    pages = tuple(model.TranscriptBlock(index, 0, (f"detail {index}",), {}) for index in range(12))
    store.publish_details(block_id, ("details",), detail.DetailLayout(80, pages, tuple(range(1, 13))))
    viewport = module.TranscriptViewport(store)
    store.set_expanded(True)
    rows = viewport._rows(0)
    _require(isinstance(rows, detail.DetailRows), "details were eagerly materialized")
    _require(len(rows) == 12 and not rows.cache, "getting detail rows rendered pages")
    _require(viewport._rows(0) is rows, "detail cache did not retain the lazy sequence")
    visible = viewport.visible(80, 2)
    _require(
        ["".join(text for _style, text in row) for row in visible] == ["detail 10", "detail 11"],
        "expanded viewport lost detail rows",
    )
    _require(viewport.layout(80, 2).rows == visible, "cached layout changed detail rows")
    _require(set(rows.cache) == {10, 11}, "viewport rendered off-screen detail pages")
    store.set_expanded(False)
    _require(
        ["".join(text for _style, text in row) for row in viewport.visible(80, 2)] == ["summary"],
        "folded viewport lost its summary",
    )
    store.set_expanded(True)
    _require(viewport.visible(80, 2) == visible, "re-expanding changed detail rows")
    _require(viewport._rows(0) is rows and set(rows.cache) == {10, 11}, "re-expanding lost lazy caching")


def _check_recovery(module: ModuleType) -> None:
    from austere.core.tools.contracts.call import ToolCall
    from austere.core.tools.flow.journal import ToolInvocationRecord

    cases = (
        ('{"command": "test"}', {"command": "test"}),
        ("[]", []),
        ("42", 42),
        ('"text"', "text"),
        ("true", True),
        ("null", None),
        ("", {}),
        ("invalid", {"_raw": "invalid"}),
    )
    for raw, expected in cases:
        call = ToolCall(id="call", name="test", arguments=raw)
        decoded = module._tool_call_arguments(call)
        _require(decoded == expected and type(decoded) is type(expected), "recovery changed decoded arguments")
        record = ToolInvocationRecord(
            invocation_id="invocation",
            run_id="run",
            step_id="step",
            node_id="tools",
            tool_call_id=call.id,
            batch_index=0,
            tool_name=call.name,
            arguments=expected if isinstance(expected, dict) else {},
        )
        _require(
            module._record_matches_pending_tool_call(record, call) is isinstance(expected, dict),
            "recovery argument matching changed",
        )


def _check_history_metadata(module: ModuleType) -> None:
    class StringSubclass(str):
        pass

    for value in ("approved", StringSubclass("approved"), module.PlanHandoffStatus.APPROVED, None, 123):
        metadata = module.HistoryMetadata.from_dict({"run_id": value, "plan_handoff_status": value})
        _require(type(metadata.run_id) is str, "metadata retained a string subclass")
        _require(metadata.run_id == ("" if value is None else str(value)), "metadata string value changed")
        expected_status = module.PlanHandoffStatus.APPROVED if value == "approved" else None
        _require(metadata.plan_handoff_status == expected_status, "metadata status normalization changed")
        _require(module.HistoryMetadata.from_dict(metadata.to_dict()) == metadata, "metadata round-trip changed")


def _check_prompt_presets(module: ModuleType) -> None:
    from austere.app import cli
    from austere.app.settings_file import load_settings
    from austere.core.prompts.profiles import contract_layer_violations

    for name in ("security", "intelligence"):
        profile = module.resolve_prompt_profile(name, None)
        _require(profile.name == name, f"shipped preset {name} was not selected")
        _require(bool(profile.layers[1].content.strip()), f"shipped preset {name} is empty")
        _require(not contract_layer_violations(profile), f"shipped preset {name} lost its framework contracts")
        _require(Path(profile.layers[1].source).is_file(), f"shipped preset {name} resource is missing")

    with TemporaryDirectory(prefix="austere-prompts-") as directory:
        path = Path(directory) / "setting.json"
        path.write_text(json.dumps({"prompts": {"active": "intelligence"}}), encoding="utf-8")
        settings = load_settings(path)
        _require(module.resolve_prompt_profile(None, settings).name == "intelligence", "built-in active failed")
        _require(module.resolve_prompt_profile("react", settings) is None, "react escape hatch failed")
        output = io.StringIO()
        with (
            patch.object(cli, "load_settings", return_value=settings),
            patch.object(cli, "_load_env_file", side_effect=AssertionError("listing loaded environment")),
            patch.object(cli, "_run", side_effect=AssertionError("listing started runtime")),
            patch.object(sys, "argv", ["austere", "--list-prompts"]),
            redirect_stdout(output),
        ):
            cli.main()
        text = output.getvalue()
        _require("intelligence\tbuiltin\t*" in text, "listing lost the active shipped preset")
        _require("security\tbuiltin" in text and "react\tbuiltin" in text, "listing lost main-surface choices")


async def _check_llm_clients() -> None:
    import httpx2

    from austere.core.llm import LLMFactory
    from austere.core.llm.messages import LLMMessage, TextBlock

    chat = {
        "id": "chat-test",
        "object": "chat.completion",
        "created": 0,
        "model": "test",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    response = {
        "id": "resp-test",
        "object": "response",
        "created_at": 0,
        "model": "test",
        "status": "completed",
        "output": [
            {
                "id": "msg-test",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "ok", "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
    }
    message = {
        "id": "msg-test",
        "type": "message",
        "role": "assistant",
        "model": "test",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    cases = (
        (
            "chat_completions",
            "/v1/chat/completions",
            chat,
            [
                {
                    **chat,
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}],
                },
            ],
        ),
        (
            "openai_responses",
            "/v1/responses",
            response,
            [
                {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "delta": "ok"},
                {"type": "response.completed", "response": response},
            ],
        ),
        (
            "anthropic_messages",
            "/v1/messages",
            message,
            [
                {"type": "message_start", "message": {**message, "content": [], "stop_reason": None}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
                {"type": "message_stop"},
            ],
        ),
    )
    for provider, path, body, events in cases:
        # Construct the actual adapter before replacing its network transport.
        llm = LLMFactory.create_llm(
            provider=provider, model_name="test", api_key="test-only", base_url="https://test.invalid/v1"
        )
        requests = []

        def respond(request, *, expected_path=path, response_body=body, stream_events=events, recorded=requests):
            payload = json.loads(request.content)
            recorded.append(payload)
            _require(request.url.path == expected_path, "LLM SDK request path changed")
            _require(payload["model"] == "test", "LLM SDK lost the model")
            if not payload.get("stream"):
                return httpx2.Response(200, json=response_body)
            content = "".join(
                (f"event: {event['type']}\n" if "type" in event else "") + f"data: {json.dumps(event)}\n\n"
                for event in stream_events
            )
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=content)

        try:
            _require(llm.client.max_retries == 0, f"{provider} enabled SDK retries")
            _require(isinstance(llm.client.timeout, httpx2.Timeout), f"{provider} uses the wrong timeout type")
            _require(
                llm.client.timeout.as_dict() == {"connect": 10.0, "read": 180.0, "write": 60.0, "pool": 30.0},
                f"{provider} changed timeout values",
            )
            original_client = llm.client
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond), trust_env=False) as http:
                llm.client = original_client.with_options(http_client=http)
                await original_client.close()
                messages = [LLMMessage(role="user", content=[TextBlock("hello")])]
                result = await llm.generate(messages, max_tokens=2)
                _require(result.message_raw.get("content") == "ok", f"{provider} lost the response text")
                chunks = [chunk async for chunk in llm.generate_stream(messages, max_tokens=2)]
                text = "".join(chunk.text for chunk in chunks if chunk.delta_type == "text")
                _require(text == "ok", f"{provider} lost the stream text")
                _require(chunks[-1].delta_type == "done", f"{provider} lost the stream completion")
                _require(chunks[-1].usage["total_tokens"] == 2, f"{provider} lost the stream usage")
                _require(len(requests) == 2, f"{provider} made unexpected requests")
        finally:
            await llm.close()


async def _check_mcp_client() -> None:
    from austere.core.tools.providers.mcp import MCPServerConfig, MCPToolProvider

    server = (
        "from mcp.server import MCPServer\n"
        "from mcp.types import CallToolResult, TextContent\n"
        "server = MCPServer('wheel-test')\n"
        "@server.tool()\n"
        "def echo(value: str) -> CallToolResult:\n"
        "    return CallToolResult(content=[TextContent(type='text', text=value)], is_error=value == 'fail')\n"
        "server.run(transport='stdio')\n"
    )
    provider = MCPToolProvider(
        [MCPServerConfig(name="wheel-test", command=sys.executable, args=["-I", "-u", "-c", server])]
    )
    async with asyncio.timeout(30), provider:
        tools = provider.list()
        _require(len(tools) == 1 and tools[0].name == "echo", "MCP discovery failed")
        _require("value" in tools[0].schema["properties"], "MCP input schema was lost")
        result = await provider.invoke("echo", {"value": "ok"})
        _require(result.status == "ok" and result.text == "ok", "MCP invocation failed")
        failed = await provider.invoke("echo", {"value": "fail"})
        _require(failed.status == "error", "MCP error result was treated as success")
    _require(not provider.connected, "MCP provider did not close")


async def _check_research() -> None:
    import shutil
    import subprocess

    from austere.core.resources import AustereResourceResolver
    from austere.core.skills import SkillRegistry, builtin_skills_root
    from austere.core.skills.tool import build_skill_provider
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.executor import ToolExecutor
    from austere.core.tools.flow.policy.set import build_default_tool_policy
    from austere.core.tools.implementations.filesystem import build_filesystem_provider

    registry = SkillRegistry(builtin_root=builtin_skills_root())
    skill = registry.get("research-graph")
    _require(skill is not None, "research skill missing")
    with TemporaryDirectory(prefix="austere-skill-wheel-") as directory:
        workspace = Path(directory)
        resolver = AustereResourceResolver.for_runtime(
            tool_output_store=None, current_run_id=lambda: "wheel", skill_registry=registry
        )
        provider = build_filesystem_provider(mode="host", workspace=[str(workspace)], resource_resolver=resolver)

        def no_approval(invocation):
            raise AssertionError("skill URI read requested approval")

        executor = ToolExecutor(provider, policy=build_default_tool_policy(), approval_callback=no_approval)
        loaded = (
            await ToolExecutor(build_skill_provider(registry)).execute(
                ToolInvocation(tool_name="skill", arguments={"name": "research-graph"}, run_id="wheel", node_id="tools")
            )
        ).result
        _require("austere://skills/research-graph/references/model.md" in loaded.text, "skill URI listing missing")
        for name in ("SKILL.md", "references/model.md", "scripts/research.py"):
            result = (
                await executor.execute(
                    ToolInvocation(
                        tool_name="read_file",
                        arguments={"file_path": "austere://skills/research-graph/" + name, "limit": 3},
                        run_id="wheel",
                        node_id="tools",
                    )
                )
            ).result
            _require(result.status == "ok" and not result.text.startswith("Error"), result.text)
        copied = workspace / "portable"
        shutil.copytree(skill.root_path, copied, ignore=shutil.ignore_patterns("__pycache__"))
        script = copied / "scripts/research.py"
        root = workspace / "graphs"

        def run(*args, data=None):
            process = subprocess.run(
                [sys.executable, "-I", "-S", "-X", "utf8", str(script), "--root", str(root), *args],
                input=json.dumps(data) if data is not None else None,
                text=True,
                encoding="utf-8",
                capture_output=True,
                cwd=workspace,
            )
            _require(process.returncode == 0, process.stderr)
            return json.loads(process.stdout)

        created = run(
            "graph",
            "create",
            "--input",
            "-",
            data={"title": "研究样例", "question": "发生了什么？", "scope": "离线样例", "depth": "标准研判"},
        )
        key = created["graph_id"]
        changed = run(
            "batch",
            key,
            "--expected-revision",
            created["revision"],
            "--reason",
            "add event",
            "--input",
            "-",
            data=[{"op": "add", "collection": "nodes", "record": {"id": "N1", "kind": "event", "label": "示例事件"}}],
        )
        run(
            "node",
            "patch",
            key,
            "N1",
            "--expected-revision",
            changed["revision"],
            "--reason",
            "clarify",
            "--input",
            "-",
            data={"set": {"detail": "offline check"}},
        )
        _require(run("node", "get", key, "N1")["record"]["label"] == "示例事件", "patch erased fields")
        run("validate", "--graph-id", key)
        for format in ("json", "markdown", "mermaid", "html"):
            target = workspace / ("report." + format)
            run("render", key, "--format", format, "--output", str(target))
            _require(target.is_file(), "report missing")
        revision = run("graph", "summary", key)["revision"]
        variables = [
            {"id": name, "role": role, "domain": [False, True], "meaning": name, "entity": "fixture", "time": "today"}
            for name, role in (("U", "background"), ("X", "endogenous"))
        ]
        case = [
            (
                "assumptions",
                {"id": "A", "label": "Explicit mechanism", "rationale": "Wheel fixture", "scope": "One case"},
            ),
            (
                "specifications",
                {
                    "id": "S",
                    "label": "Finite model",
                    "scope": "One case",
                    "variables": variables,
                    "equations": [
                        {"id": "E", "target": "X", "expression": {"op": "var", "name": "U"}, "assumption_ids": ["A"]}
                    ],
                },
            ),
            ("branches", {"id": "B", "label": "Case", "specification_id": "S", "acceptance_ids": []}),
            (
                "interventions",
                {"id": "I", "label": "Set X false", "specification_id": "S", "assignments": {"X": False}},
            ),
            (
                "investigations",
                {
                    "id": "Q",
                    "original_question": "What if X is false?",
                    "scope": "Fixture",
                    "horizon": "today",
                    "status": "ready",
                    "acceptance_criteria": ["Compute the declared class"],
                    "targets": [
                        {"id": "T", "kind": "counterfactual", "branch_id": "B", "intervention_id": "I", "outcome": "X"}
                    ],
                },
            ),
        ]
        created_case = run(
            "batch",
            key,
            "--expected-revision",
            revision,
            "--reason",
            "Finite case",
            "--input",
            "-",
            data=[{"op": "add", "collection": name, "record": record} for name, record in case]
            + [{"op": "patch", "collection": "metadata", "set": {"investigation_id": "Q"}}],
        )
        solved = run(
            "solve",
            key,
            "--branch",
            "B",
            "--intervention",
            "I",
            "--outcome",
            "X",
            "--expected-revision",
            created_case["revision"],
            "--reason",
            "Compute",
        )
        _require(
            solved["result"]["values"] == [False] and solved["result"]["result_status"] == "exact",
            "causal solve failed",
        )
        _require(run("graph", "status", key)["ready_to_report"], "finite case is not ready")
        _require(
            not run("graph", "status", key, "--revision", revision)["ready_to_report"],
            "historical snapshot was overwritten",
        )
        run("render", key, "--format", "html", "--output", str(workspace / "counterfactual.html"))
        run("graph", "list")


async def _check_chrome_screenshot() -> None:
    import re
    import shutil
    import subprocess
    from importlib.metadata import requires

    from austere.core.resources import AustereResourceResolver
    from austere.core.skills import SkillRegistry, builtin_skills_root
    from austere.core.skills.tool import build_skill_provider
    from austere.core.tools.contracts.invocation import ToolInvocation
    from austere.core.tools.flow.executor import ToolExecutor
    from austere.core.tools.implementations.filesystem import build_filesystem_provider

    dependencies = requires("austere") or []
    _require(
        any(re.match(r"^playwright(?:\s|[<>=!~]|$)", item, re.IGNORECASE) and ";" not in item for item in dependencies),
        "Playwright must be an unconditional runtime dependency",
    )
    importlib.import_module("playwright.async_api")

    registry = SkillRegistry(builtin_root=builtin_skills_root())
    skill = registry.get("chrome-screenshot")
    _require(skill is not None, "Chrome screenshot skill missing")
    loaded = (
        await ToolExecutor(build_skill_provider(registry)).execute(
            ToolInvocation(tool_name="skill", arguments={"name": "chrome-screenshot"}, run_id="wheel", node_id="tools")
        )
    ).result
    _require("Execution path:" in loaded.text and "Python interpreter:" in loaded.text, "Chrome script paths missing")
    with TemporaryDirectory(prefix="austere-chrome-wheel-") as directory:
        workspace = Path(directory)
        resolver = AustereResourceResolver.for_runtime(
            tool_output_store=None, current_run_id=lambda: "wheel", skill_registry=registry
        )
        provider = build_filesystem_provider(mode="host", workspace=[str(workspace)], resource_resolver=resolver)
        for name in ("SKILL.md", "scripts/screenshot.py"):
            result = (
                await ToolExecutor(provider).execute(
                    ToolInvocation(
                        tool_name="read_file",
                        arguments={"file_path": "austere://skills/chrome-screenshot/" + name, "limit": 3},
                        run_id="wheel",
                        node_id="tools",
                    )
                )
            ).result
            _require(result.status == "ok" and not result.text.startswith("Error"), result.text)
        script = workspace / "screenshot.py"
        shutil.copyfile(skill.root_path / "scripts/screenshot.py", script)
        command = [sys.executable, "-I", "-S", str(script)]
        help_result = subprocess.run([*command, "--help"], cwd=workspace, capture_output=True, text=True, timeout=10)
        _require(help_result.returncode == 0 and "--wait-selector" in help_result.stdout, "isolated Chrome help failed")
        page = workspace / "page.html"
        page.write_text("<h1>Local page</h1>", encoding="utf-8")
        result = subprocess.run(
            [*command, str(page), "--output", str(workspace / "shot.png")],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=10,
        )
        _require(result.returncode == 1, "Chromium helper did not fail cleanly with site-packages hidden")
        data = json.loads(result.stdout)
        _require(
            data["stage"] == "dependency" and "required dependencies" in data["error"] and "uv sync" in data["error"],
            "missing dependency hint lost",
        )
        _require(data["cleanup_ok"] and not data["image_written"], "missing dependency created a browser artifact")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


if __name__ == "__main__":
    raise SystemExit(main())

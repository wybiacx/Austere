"""Interactive REPL for core_v2 ReAct (M4).

Independent from app/repl.py: uses GraphEngine + build_react_graph + typed events.
"""

from __future__ import annotations

from app.config import resolve_config, resolve_model_name
from app.runners_v2 import run_react_v2
from app.runtime_v2 import AgentRuntimeV2
from core_v2.context.memory_store import ItemKind, MemoryStore
from core_v2.runtime.run import Run
from tui.events_v2 import on_tool_approval_v2
from tui.markdown import print_fragments, rule
from tui.prompt import read_prompt
from tui.renderer import print_banner
from tui.style import set_ui_status


_COMMANDS = (
    "/help", "/exit", "/quit",
    "/messages", "/clear", "/stats",
    "/compact", "/summary", "/approval", "/tools",
)


async def repl_v2(
    provider: str,
    model: str | None,
    use_mcp: bool = False,
    mcp_mode: str = "sandbox",
    mcp_workspace: list[str] | None = None,
    token_budget: int = 800000,
    compact_threshold: float = 0.8,
    max_steps: int = 30,
) -> None:
    model_name = resolve_model_name(provider, model)
    llm_config = resolve_config(provider, model_name)
    set_ui_status(
        mode="react-v2",
        provider=provider,
        model=model_name,
        stream=True,
        mcp=use_mcp,
    )

    runtime = AgentRuntimeV2(
        llm_config=llm_config,
        use_mcp=use_mcp,
        mcp_mode=mcp_mode,
        mcp_workspace=mcp_workspace,
        max_steps=max_steps,
        token_budget=token_budget,
        compact_threshold=compact_threshold,
    )
    await runtime.start(approval_callback=on_tool_approval_v2)

    print_banner("core_v2 ReAct", provider, model_name, mcp=use_mcp, stream=True)
    runs: list[Run] = []

    try:
        while True:
            try:
                user_input = (await read_prompt("You> ")).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not user_input:
                continue

            if user_input.startswith("/"):
                if _handle_command(user_input, runtime, runs) == "exit":
                    break
                continue

            print()
            try:
                run = await run_react_v2(runtime, user_input)
                runs.append(run)
            except Exception as exc:
                print_fragments([("class:error", f"\n[ERROR] {exc}\n")])
            print()
    finally:
        await runtime.close()


def _handle_command(user_input: str, runtime: AgentRuntimeV2, runs: list[Run]) -> str | None:
    cmd = user_input.lower().split()[0]
    if cmd in ("/exit", "/quit"):
        print("Goodbye!")
        return "exit"
    if cmd == "/help":
        _print_help()
        return None
    if cmd == "/messages":
        _print_messages(runtime.memory)
        return None
    if cmd == "/clear":
        runtime.clear_memory()
        runs.clear()
        print("Conversation cleared.\n")
        return None
    if cmd == "/stats":
        _print_stats(runs, runtime)
        return None
    if cmd == "/compact":
        runtime.force_compact = True
        print("Will compact conversation on next turn.\n")
        return None
    if cmd == "/summary":
        _print_summary(runtime.memory)
        return None
    if cmd == "/approval":
        from tui.style import toggle_approval_auto
        auto = toggle_approval_auto()
        print(f"Approval mode: {'auto' if auto else 'manual'}\n")
        return None
    if cmd == "/tools":
        _print_tools(runtime)
        return None
    print_fragments([
        ("class:warn", f"Unknown command: {cmd}. "),
        ("", "Type /help for available commands.\n"),
    ])
    return None


def _print_help() -> None:
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", "Commands (core_v2 ReAct)"),
        ("", "\n"),
        ("class:cmd", "  /exit, /quit    "), ("", "退出\n"),
        ("class:cmd", "  /messages       "), ("", "打印 memory items\n"),
        ("class:cmd", "  /clear          "), ("", "清空对话\n"),
        ("class:cmd", "  /stats          "), ("", "打印 run/step/token 统计\n"),
        ("class:cmd", "  /compact        "), ("", "下一轮强制 compact\n"),
        ("class:cmd", "  /summary        "), ("", "打印最近一次 summary\n"),
        ("class:cmd", "  /tools          "), ("", "打印可用工具\n"),
        ("class:cmd", "  /approval       "), ("", "切换 manual/auto 授权 (Shift+Tab 等效)\n"),
        ("class:border", rule()),
        ("", "\n"),
    ])


def _print_messages(memory: MemoryStore) -> None:
    items = list(memory.items())
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", f"Memory ({len(items)} items)"),
        ("", "\n"),
    ])
    for i, item in enumerate(items):
        if item.kind == ItemKind.SUMMARY:
            text = str(item.content)[:200]
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:phase", "SUMMARY: "),
                ("", text),
                ("", "\n"),
            ])
        elif item.kind == ItemKind.TOOL_RESULT:
            obs = item.content
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:tool", f"tool {obs.tool_name} "),
                ("class:muted", f"status={obs.result.status}: "),
                ("", obs.result.text[:200]),
                ("", "\n"),
            ])
        elif item.kind == ItemKind.ARTIFACT:
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:event", "artifact: "),
                ("", item.content.summary()[:200]),
                ("", "\n"),
            ])
        elif item.kind == ItemKind.MESSAGE:
            content = item.content
            role = content.get("role", "")
            tc = content.get("tool_calls")
            if tc:
                names = [t["function"]["name"] for t in tc]
                print_fragments([
                    ("class:muted", f"  [{i}] "),
                    ("class:event", "assistant -> tool_calls: "),
                    ("", str(names)),
                    ("", "\n"),
                ])
            else:
                text = str(content.get("content", ""))[:200]
                style = "class:ok" if role == "user" else "class:event"
                print_fragments([
                    ("class:muted", f"  [{i}] "),
                    (style, f"{role}: "),
                    ("", text),
                    ("", "\n"),
                ])
    print_fragments([("class:border", rule()), ("", "\n")])


def _print_summary(memory: MemoryStore) -> None:
    latest = memory.latest_summary()
    if latest is None:
        print("No summary yet.\n")
        return
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", f"Latest Summary (id={latest.id})"),
        ("", "\n"),
        ("", str(latest.content)),
        ("", "\n"),
        ("class:border", rule()),
        ("", "\n"),
    ])


def _print_tools(runtime: AgentRuntimeV2) -> None:
    definitions = runtime.executor.provider.list()
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", f"Tools ({len(definitions)})"),
        ("", "\n"),
    ])
    for d in definitions:
        print_fragments([
            ("class:tool", f"  - {d.name}  "),
            ("class:muted", f"provider={d.provider or '-'} risk={d.risk.value}: "),
            ("", d.description),
            ("", "\n"),
        ])
    print_fragments([("class:border", rule()), ("", "\n")])


def _print_stats(runs: list[Run], runtime: AgentRuntimeV2) -> None:
    steps = [step for run in runs for step in run.state.steps]
    artifacts = [a for run in runs for a in run.artifacts.list()]
    summary_count = sum(1 for _ in runtime.memory.items(kind=ItemKind.SUMMARY))
    total_tokens = sum(step.usage.total_tokens for step in steps)
    print_fragments([
        ("", "Runs: "), ("class:ok", str(len(runs))),
        ("", "  Steps: "), ("class:ok", str(len(steps))),
        ("", "  Memory items: "), ("class:ok", str(len(runtime.memory))),
        ("", "  Artifacts: "), ("class:ok", str(len(artifacts))),
        ("", "  Summaries: "), ("class:ok", str(summary_count)),
        ("", "  Tokens: "), ("class:ok", f"{total_tokens:,}"),
        ("", "\n"),
        ("class:muted", f"Context: budget={runtime.token_budget} threshold={runtime.compact_threshold}\n"),
    ])
    if steps:
        by_node: dict[str, int] = {}
        for step in steps:
            by_node[step.node_id] = by_node.get(step.node_id, 0) + 1
        print_fragments([("class:muted", f"Steps by node: {by_node}\n")])

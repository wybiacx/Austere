"""Higher-level REPL rendering helpers."""

from tui.markdown import print_fragments, print_markdown, rule, term_width


def print_result(title: str, result: str) -> None:
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:phase", title),
        ("", "\n"),
    ])
    print_markdown(result)
    print_fragments([("class:border", rule()), ("", "\n")])


def print_memory(memory, title: str):
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", title),
    ])
    for i, message in enumerate(memory.messages):
        role = message["role"]
        content = message.get("content", "")
        if role == "tool":
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:tool", f"tool id={message.get('tool_call_id')}: "),
                ("", content[:150]),
            ])
        elif role == "assistant" and message.get("tool_calls"):
            names = [tool_call["function"]["name"] for tool_call in message["tool_calls"]]
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:event", "assistant -> tool_calls: "),
                ("", str(names)),
            ])
        elif role == "assistant":
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:event", "assistant: "),
                ("", content[:250]),
            ])
        elif role == "user":
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:ok", "user: "),
                ("", content[:250]),
            ])
        elif role == "system":
            print_fragments([
                ("class:muted", f"  [{i}] system: "),
                ("", content[:150]),
            ])


def print_react_messages(memory) -> None:
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", f"Messages ({len(memory.messages)})"),
    ])
    for i, message in enumerate(memory.messages):
        role = message["role"]
        content = message.get("content", "")
        if role == "tool":
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:tool", f"tool id={message.get('tool_call_id')}: "),
                ("", content[:150]),
            ])
        elif role == "assistant" and message.get("tool_calls"):
            names = [tool_call["function"]["name"] for tool_call in message["tool_calls"]]
            args = [tool_call["function"]["arguments"] for tool_call in message["tool_calls"]]
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:event", "assistant -> tool_calls: "),
                ("", str(list(zip(names, args)))),
            ])
        elif role == "assistant":
            reasoning = message.get("reasoning") or message.get("reasoning_content") or ""
            if reasoning:
                print_fragments([
                    ("class:muted", f"  [{i}] "),
                    ("class:event", "assistant "),
                    ("class:reasoning", f"(reasoning: {reasoning[:150]}): "),
                    ("", content[:200]),
                ])
            else:
                print_fragments([
                    ("class:muted", f"  [{i}] "),
                    ("class:event", "assistant: "),
                    ("", content[:200]),
                ])
        elif role == "user":
            print_fragments([
                ("class:muted", f"  [{i}] "),
                ("class:ok", "user: "),
                ("", content[:200]),
            ])
        elif role == "system":
            print_fragments([
                ("class:muted", f"  [{i}] system: "),
                ("", content[:150]),
            ])
    print_fragments([("class:border", rule()), ("", "\n")])


def print_banner(agent_type: str, provider: str, model: str, mcp: bool = False, stream: bool = False):
    stream_info = " [stream]" if stream else ""
    mcp_info = " [MCP]" if mcp else ""
    width = term_width()
    print_fragments([
        ("class:border", "\n╭" + "─" * (width - 2) + "╮"),
        ("", "\n"),
        ("class:border", "│ "),
        ("class:title", f"Agentic Learn · {agent_type}{mcp_info}{stream_info}".ljust(width - 4)),
        ("class:border", " │"),
        ("", "\n"),
        ("class:border", "│ "),
        ("", f"Provider: {provider}    Model: {model}".ljust(width - 4)),
        ("class:border", " │"),
        ("", "\n"),
        ("class:border", "│ "),
        ("class:muted", "Type /help for commands, /exit to quit. Tab completes commands.".ljust(width - 4)),
        ("class:border", " │"),
        ("", "\n"),
        ("class:border", "╰" + "─" * (width - 2) + "╯"),
        ("", "\n"),
    ])


def print_help(current_mode: str, max_clarify: int, max_exec: int, reflection_rounds: int):
    print_fragments([
        ("class:border", "\n" + rule()),
        ("", "\n"),
        ("class:title", "Commands"),
        ("", "\n"),
        ("class:cmd", "  /mode <react|plan|reflect>  "),
        ("", "切换 Agent 模式\n"),
        ("class:cmd", "  /exit, /quit                "),
        ("", "退出\n"),
    ])
    if current_mode == "react":
        print_fragments([
            ("class:cmd", "  /messages                   "),
            ("", "打印对话历史\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空对话历史\n"),
            ("class:cmd", "  /stats                      "),
            ("", "打印 token 统计"),
        ])
    elif current_mode == "plan":
        print_fragments([
            ("class:cmd", "  /messages                   "),
            ("", "打印 Plan / Executor / Summary 三个 memory\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空所有 memory\n"),
            ("class:cmd", "  /clarify N                  "),
            ("", f"设置最大澄清轮数 (当前: {max_clarify})\n"),
            ("class:cmd", "  /exec N                     "),
            ("", f"设置最大执行迭代数 (当前: {max_exec})"),
        ])
    elif current_mode == "reflect":
        print_fragments([
            ("class:cmd", "  /messages                   "),
            ("", "打印 Generate / Critic / Improver 三个 memory\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空所有 memory\n"),
            ("class:cmd", "  /rounds N                   "),
            ("", f"设置反思轮数 (当前: {reflection_rounds})"),
        ])
    print_fragments([("", "\n"), ("class:border", rule()), ("", "\n")])


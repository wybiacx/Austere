"""Higher-level REPL rendering helpers."""

from tui.markdown import print_fragments, print_markdown, rule, term_width


def print_result(title: str, result: str) -> None:
    print_fragments(
        [
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:phase", title),
            ("", "\n"),
        ]
    )
    print_markdown(result)
    print_fragments([("class:border", rule()), ("", "\n")])


def print_memory(memory, title: str):
    print_fragments(
        [
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:title", title),
        ]
    )
    for i, message in enumerate(memory.messages):
        role = message["role"]
        content = message.get("content", "")
        if role == "tool":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:tool", f"tool id={message.get('tool_call_id')}: "),
                    ("", content[:150]),
                ]
            )
        elif role == "assistant" and message.get("tool_calls"):
            names = [tool_call["function"]["name"] for tool_call in message["tool_calls"]]
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:event", "assistant -> tool_calls: "),
                    ("", str(names)),
                ]
            )
        elif role == "assistant":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:event", "assistant: "),
                    ("", content[:250]),
                ]
            )
        elif role == "user":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:ok", "user: "),
                    ("", content[:250]),
                ]
            )
        elif role == "system":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] system: "),
                    ("", content[:150]),
                ]
            )


def print_react_messages(memory) -> None:
    print_fragments(
        [
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:title", f"Messages ({len(memory.messages)})"),
        ]
    )
    for i, message in enumerate(memory.messages):
        role = message["role"]
        content = message.get("content", "")
        if role == "tool":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:tool", f"tool id={message.get('tool_call_id')}: "),
                    ("", content[:150]),
                ]
            )
        elif role == "assistant" and message.get("tool_calls"):
            names = [tool_call["function"]["name"] for tool_call in message["tool_calls"]]
            args = [tool_call["function"]["arguments"] for tool_call in message["tool_calls"]]
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:event", "assistant -> tool_calls: "),
                    ("", str(list(zip(names, args)))),
                ]
            )
        elif role == "assistant":
            reasoning = message.get("reasoning") or message.get("reasoning_content") or ""
            if reasoning:
                print_fragments(
                    [
                        ("class:muted", f"  [{i}] "),
                        ("class:event", "assistant "),
                        ("class:reasoning", f"(reasoning: {reasoning[:150]}): "),
                        ("", content[:200]),
                    ]
                )
            else:
                print_fragments(
                    [
                        ("class:muted", f"  [{i}] "),
                        ("class:event", "assistant: "),
                        ("", content[:200]),
                    ]
                )
        elif role == "user":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] "),
                    ("class:ok", "user: "),
                    ("", content[:200]),
                ]
            )
        elif role == "system":
            print_fragments(
                [
                    ("class:muted", f"  [{i}] system: "),
                    ("", content[:150]),
                ]
            )
    print_fragments([("class:border", rule()), ("", "\n")])


def print_banner(agent_type: str, provider: str, model: str, mcp: bool = False, stream: bool = False):
    stream_info = " [stream]" if stream else ""
    mcp_info = " [MCP]" if mcp else ""
    width = term_width()
    print_fragments(
        [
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
        ]
    )


def print_help():
    print_fragments(
        [
            ("class:border", "\n" + rule()),
            ("", "\n"),
            ("class:title", "Commands"),
            ("", "\n"),
            ("class:cmd", "  /exit, /quit                "),
            ("", "退出\n"),
            ("class:cmd", "  /messages                   "),
            ("", "打印对话历史\n"),
            ("class:cmd", "  /clear                      "),
            ("", "清空对话历史\n"),
            ("class:cmd", "  /stats                      "),
            ("", "打印 token 统计"),
            ("", "\n"),
            ("class:border", rule()),
            ("", "\n"),
        ]
    )

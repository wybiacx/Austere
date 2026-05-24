"""Agent execution adapters used by the REPL loop."""

from core.agent.austere_react import AustereReAct

from tui.activity import ActivityCursor
from tui.events import on_event_styled, on_tool_approval, reset_event_stream
from tui.markdown import flush_markdown_stream


async def run_react(agent: AustereReAct, user_input: str, stream: bool = False):
    reset_event_stream()
    async with ActivityCursor() as cursor:
        event_callback = cursor.wrap_event(on_event_styled)
        approval_callback = cursor.wrap_async_callback(on_tool_approval)
        if stream:
            await agent.run_stream(
                user_input,
                on_event=event_callback,
                on_tool_approval=approval_callback,
            )
            flush_markdown_stream()
        else:
            await agent.run(
                user_input,
                on_event=event_callback,
                on_tool_approval=approval_callback,
            )
    print()

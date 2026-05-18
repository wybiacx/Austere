"""Agent execution adapters used by the REPL loop."""

from core.agent.austere_plan_solve import AusterePlanSolve
from core.agent.austere_react import AustereReAct
from core.agent.austere_reflection import AustereReflection

from tui.activity import ActivityCursor
from tui.events import on_clarity, on_event_styled, on_tool_approval, reset_event_stream
from tui.markdown import flush_markdown_stream
from tui.renderer import print_result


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


async def run_plan(agent: AusterePlanSolve, user_input: str, max_clarify: int, max_exec: int, stream: bool = False):
    reset_event_stream()
    async with ActivityCursor() as cursor:
        event_callback = cursor.wrap_event(on_event_styled)
        clarity_callback = cursor.wrap_async_callback(on_clarity)
        if stream:
            result = await agent.run_stream(
                user_input,
                on_clarity=clarity_callback,
                on_event=event_callback,
                max_clarify_rounds=max_clarify,
                max_executor_iterations=max_exec,
            )
        else:
            result = await agent.run(
                user_input,
                on_clarity=clarity_callback,
                on_event=event_callback,
                max_clarify_rounds=max_clarify,
                max_executor_iterations=max_exec,
            )
    flush_markdown_stream()
    print_result("Result", result)


async def run_reflection(agent: AustereReflection, user_input: str, max_iters: int, rounds: int, stream: bool = False):
    reset_event_stream()
    async with ActivityCursor() as cursor:
        event_callback = cursor.wrap_event(on_event_styled)
        if stream:
            result = await agent.run_stream(
                user_input,
                on_event=event_callback,
                max_iterations=max_iters,
                reflection_rounds=rounds,
            )
        else:
            result = await agent.run(
                user_input,
                on_event=event_callback,
                max_iterations=max_iters,
                reflection_rounds=rounds,
            )
    flush_markdown_stream()
    print_result("Result", result)

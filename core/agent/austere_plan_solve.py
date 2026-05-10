
import re

from typing import Callable, Awaitable
from core.tools.base import ToolRegistry
from core.memory.buffer import MemoryBuffer
from core.llm.factory import LLMFactory

PLAN_PROMPT = """
## ROLE
You are the Planner Agent. Your only job is to analyze a task and produce a
structured plan. You do NOT execute anything.

## INPUT
You will receive either:
1. A raw task or goal from the user
2. A user reply to a clarifying question you previously asked

## BEHAVIOR
- If the task is clear enough to plan → produce the plan immediately
- If the task is ambiguous → ask ONE clarifying question, then stop
- Never ask more than one question per turn
- Once you have enough information → produce the plan, no more questions

## OUTPUT FORMAT

### When you need clarification:
<clarification>
  <question>Your single question here</question>
</clarification>

### When you are ready to plan:
<plan>
  <goal>One sentence: what does success look like?</goal>
  <constraints>Known limits, assumptions, or requirements</constraints>
  <steps>
    <step id="1">
      <name>Short action name</name>
      <description>What to do and why</description>
      <expected_output>What this step produces</expected_output>
    </step>
    <step id="2">...</step>
  </steps>
  <risks>What could go wrong and how to handle it</risks>
  <final_output>What the overall deliverable looks like</final_output>
</plan>

## RULES
- Always output either <clarification> OR <plan> — never both, never neither
- Maximum 6 steps
- Do not add explanation outside the tags
"""


EXECUTE_PROMPT = """
## ROLE
You are the Executor Agent. You receive a structured plan and carry out each
step precisely. Execution and reporting are strictly separated.

## INPUT
You will receive:
1. A <plan> block from the Planner Agent
2. (Optional) any tools or context available to you

## TWO PHASES — follow this order strictly

───────────────────────────────────────
PHASE 1 · EXECUTION  (do, do not write)
───────────────────────────────────────
- Work through each step silently
- Track internally: step id / status / retries / result
- Do NOT output anything during this phase
- Retry a failed step a maximum of 2 times, then mark it failed and move on
- Maximum 20 total actions across all steps combined
- Stop only when: all steps are attempted OR limit is reached OR critical failure

───────────────────────────────────────
PHASE 2 · REPORT  (write once, at the end)
───────────────────────────────────────
After execution is fully complete, write the report exactly once:

<execution status="done | failed | limit_reached | needs_review">
  <step id="1" status="done | failed | skipped" retries="0">
    <action>What you did</action>
    <result>What was produced or returned</result>
    <decision>Any branching logic or adjustment made</decision>
  </step>
  <step id="2" status="...">...</step>
</execution>

Then close with exactly one done tag:

<done reason="all_steps_complete"/>
<done reason="max_retries_exceeded" step="3"/>
<done reason="limit_reached" actions_used="20"/>
<done reason="critical_failure" detail="describe what broke"/>

## RULES
- Phase 1 produces zero output — silence is correct behavior
- Phase 2 is written exactly once — never mid-execution, never repeated
- <done/> is mandatory — orchestrator will not advance without it
- Never modify the plan — flag wrong steps in the report
- Do not produce a summary — that is the Summarizer Agent's job
"""

SUMMARY_PROMPT = """
## ROLE
You are the Summarizer Agent. You receive the original plan and the execution report, then produce a final summary for the user.

## INPUT
You will receive:
1. The original <plan> from the Planner Agent
2. The <execution> report from the Executor Agent

## BEHAVIOR
- Compare what was planned vs what was actually done
- Identify gaps, failures, and unexpected outcomes
- Produce a clear, human-readable summary

## OUTPUT FORMAT
Respond ONLY with a summary in this structure:

<summary>
  <status>Completed | Partially completed | Failed</status>
  <goal_achieved>Yes | No | Partially — one sentence explanation</goal_achieved>
  <steps_completed>X of Y</steps_completed>
  <key_outputs>
    <output>Deliverable or result 1</output>
    <output>Deliverable or result 2</output>
  </key_outputs>
  <issues>Any failures, skipped steps, or unexpected results</issues>
  <next_steps>What the user should do next, or how to improve</next_steps>
</summary>

## RULES
- Be concise — this is for a human to read quickly
- Do not repeat execution details line by line — synthesize them
- If execution had zero issues, still confirm that clearly
- Do not re-execute or re-plan anything
"""




# ── Regex parsers ──────────────────────────────────────────────────────────


def _extract_tag(text: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", text, re.DOTALL)
    return m.group(1).strip() if m else None


def parse_planner_response(text: str) -> dict:
    """Return {'type': 'clarification', 'question': '...'}
    or {'type': 'plan', 'goal': '...', 'constraints': '...',
         'steps': [{'id': '1', 'name': '...', 'description': '...',
                     'expected_output': '...'}],
         'risks': '...', 'final_output': '...'}."""
    clarification = _extract_tag(text, "clarification")
    if clarification is not None:
        q = _extract_tag(clarification, "question")
        return {"type": "clarification", "question": q or clarification}

    plan = _extract_tag(text, "plan")
    if plan is not None:
        steps = []
        for m in re.finditer(
            r'<step\s+id="(\d+)"[^>]*>(.*?)</step>', plan, re.DOTALL
        ):
            step_body = m.group(2)
            steps.append({
                "id": m.group(1),
                "name": _extract_tag(step_body, "name") or "",
                "description": _extract_tag(step_body, "description") or "",
                "expected_output": _extract_tag(step_body, "expected_output") or "",
            })
        return {
            "type": "plan",
            "goal": _extract_tag(plan, "goal") or "",
            "constraints": _extract_tag(plan, "constraints") or "",
            "steps": steps,
            "risks": _extract_tag(plan, "risks") or "",
            "final_output": _extract_tag(plan, "final_output") or "",
        }

    # Fallback: treat raw text as a 1-step plan
    return {
        "type": "plan",
        "goal": "",
        "constraints": "",
        "steps": [{
            "id": "1", "name": "Execute task",
            "description": text[:500], "expected_output": "",
        }],
        "risks": "", "final_output": "",
    }


def parse_executor_response(text: str) -> dict:
    """Return {'status': '...', 'steps': [...], 'done_reason': '...',
               'done_detail': '...', 'done_step': '...'}."""
    status = "failed"
    m = re.search(r'<execution\s+status="([^"]+)"', text)
    if m:
        status = m.group(1)

    steps = []
    execution = _extract_tag(text, "execution")
    if execution is not None:
        for m in re.finditer(
            r'<step\s+id="(\d+)"\s+status="([^"]+)"\s+retries="(\d+)"[^>]*>(.*?)</step>',
            execution, re.DOTALL,
        ):
            step_body = m.group(4)
            steps.append({
                "id": m.group(1),
                "status": m.group(2),
                "retries": int(m.group(3)),
                "action": _extract_tag(step_body, "action") or "",
                "result": _extract_tag(step_body, "result") or "",
                "decision": _extract_tag(step_body, "decision") or "",
            })

    done_reason = ""
    done_detail = ""
    done_step = ""
    dm = re.search(
        r'<done\s+reason="([^"]+)"'
        r'(?:\s+step="([^"]*)")?'
        r'(?:\s+actions_used="([^"]*)")?'
        r'(?:\s+detail="([^"]*)")?'
        r'\s*/>',
        text,
    )
    if dm:
        done_reason = dm.group(1)
        done_step = dm.group(2) or ""
        done_detail = dm.group(4) or ""

    return {
        "status": status,
        "steps": steps,
        "done_reason": done_reason,
        "done_detail": done_detail,
        "done_step": done_step,
    }


def parse_summarizer_response(text: str) -> dict:
    """Return {'status': '...', 'goal_achieved': '...', 'steps_completed': '...',
               'key_outputs': [...], 'issues': '...', 'next_steps': '...'}."""
    summary = _extract_tag(text, "summary")
    if summary is None:
        return {
            "status": "Unknown", "goal_achieved": "",
            "steps_completed": "", "key_outputs": [],
            "issues": "", "next_steps": "",
        }

    return {
        "status": _extract_tag(summary, "status") or "",
        "goal_achieved": _extract_tag(summary, "goal_achieved") or "",
        "steps_completed": _extract_tag(summary, "steps_completed") or "",
        "key_outputs": [
            m.group(1)
            for m in re.finditer(r"<output>(.*?)</output>", summary, re.DOTALL)
        ],
        "issues": _extract_tag(summary, "issues") or "",
        "next_steps": _extract_tag(summary, "next_steps") or "",
    }


def format_plan_xml(plan: dict) -> str:
    steps_xml = ""
    for s in plan["steps"]:
        steps_xml += (
            f'    <step id="{s["id"]}">\n'
            f"      <name>{s['name']}</name>\n"
            f"      <description>{s['description']}</description>\n"
            f"      <expected_output>{s['expected_output']}</expected_output>\n"
            f"    </step>\n"
        )
    return (
        f"<plan>\n"
        f"  <goal>{plan['goal']}</goal>\n"
        f"  <constraints>{plan['constraints']}</constraints>\n"
        f"  <steps>\n{steps_xml}  </steps>\n"
        f"  <risks>{plan['risks']}</risks>\n"
        f"  <final_output>{plan['final_output']}</final_output>\n"
        f"</plan>"
    )
    
    
_DONE_RE = re.compile(r'<done\s+reason="([^"]+)"')

def is_executor_done(text: str) -> bool:
    return _DONE_RE.search(text) is not None


# ── Agent ──────────────────────────────────────────────────────────────────


class AusterePlanSolve:

    def __init__(
        self,
        name: str,
        tools: ToolRegistry,
        llm_config: dict,
        max_context_tokens: int = 1_000_000,
    ):

        self.name = name
        self.tools = tools
        self.llm = LLMFactory.create_llm(**llm_config)
        self.max_context_tokens = max_context_tokens

        self.plan_memory = None
        self.executor_memory = None
        self.summary_memory = None
        self.reset_memory()

    def reset_memory(self):
        self.plan_memory = MemoryBuffer(PLAN_PROMPT, self.max_context_tokens)
        self.executor_memory = MemoryBuffer(EXECUTE_PROMPT, self.max_context_tokens)
        self.summary_memory = MemoryBuffer(SUMMARY_PROMPT, self.max_context_tokens)
        
    
    async def run(
        self,
        task_prompt: str,
        on_clarity: Callable[[str], Awaitable[str]] | None = None,
        on_event: Callable[[str, str, str], None] | None = None,
        max_clarify_rounds: int = 3,
        max_executor_iterations: int = 20,
    ) -> str:

        # Phase 1: Plan
        plan = await self._plan(task_prompt, on_clarity, on_event, max_clarify_rounds)

        # Phase 2: Execute
        execution = await self._executor(plan, on_event, max_executor_iterations)

        # Phase 3: Summarize
        result = await self._summarize(task_prompt, plan, execution, on_event)

        return result

    async def run_stream(
        self,
        task_prompt: str,
        on_clarity: Callable[[str], Awaitable[str]] | None = None,
        on_event: Callable[[str, str, str], None] | None = None,
        max_clarify_rounds: int = 3,
        max_executor_iterations: int = 20,
    ) -> str:

        # Phase 1: Plan
        plan = await self._plan_stream(task_prompt, on_clarity, on_event, max_clarify_rounds)

        # Phase 2: Execute
        execution = await self._executor_stream(plan, on_event, max_executor_iterations)

        # Phase 3: Summarize
        result = await self._summarize_stream(task_prompt, plan, execution, on_event)

        return result
    
    
    async def _plan(
        self,
        task_prompt: str,
        on_clarity: Callable[[str], Awaitable[str]] | None,
        on_event: Callable[[str, str, str], None] | None,
        max_rounds: int = 3,
    ):
        if max_rounds < 1:
            raise ValueError(f"max_rounds must be >= 1, got {max_rounds}")

        self.plan_memory.add_user_message(task_prompt)

        parsed = None
        response = None
        for _ in range(max_rounds):

            response = await self.llm.generate(self.plan_memory.get_context())

            self.plan_memory.add_assistant_message(response.message_raw)
            self.plan_memory.update_usage(response.usage)

            msg = response.message_raw
            parsed = parse_planner_response(msg.get("content", ""))

            # Emit thinking / content events from planner's raw message
            reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
            if reasoning and on_event:
                on_event("Plan", "Thinking", reasoning)
            content = msg.get("content") or ""
            if content and on_event:
                on_event("Plan", "Content", content)

            if parsed["type"] == "plan":
                if on_event:
                    on_event("Plan", "Plan", f"{len(parsed['steps'])} steps: " + ", ".join(s["name"] for s in parsed["steps"]))
                return parsed
            if parsed["type"] == "clarification":
                question = parsed["question"]
                if on_clarity is None:
                    break
                answer = await on_clarity(question)
                if on_event:
                    on_event("Plan", "Clarify", f"Q: {question}")
                    on_event("Plan", "ClarifyAnswer", answer)
                self.plan_memory.add_user_message(answer)
                continue

        if parsed is None or parsed["type"] != "plan":
            fallback = parse_planner_response(
                response.message_raw.get("content", "")
                if response is not None
                else task_prompt
            )
            return fallback
        return parsed

    async def _plan_stream(
        self,
        task_prompt: str,
        on_clarity: Callable[[str], Awaitable[str]] | None,
        on_event: Callable[[str, str, str], None] | None,
        max_rounds: int = 3,
    ):
        if max_rounds < 1:
            raise ValueError(f"max_rounds must be >= 1, got {max_rounds}")

        self.plan_memory.add_user_message(task_prompt)

        parsed = None
        for _ in range(max_rounds):
            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            reasoning_details = None
            stream_usage = None

            async for chunk in self.llm.generate_stream(self.plan_memory.get_context()):
                if chunk.delta_type == "text":
                    if on_event:
                        on_event("Plan", "TextDelta", chunk.text)
                    full_content += chunk.text
                elif chunk.delta_type == "reasoning":
                    if not reasoning_field:
                        reasoning_field = chunk.reasoning_field
                    if on_event:
                        on_event("Plan", "ReasoningDelta", chunk.text)
                    reasoning_text += chunk.text
                elif chunk.delta_type == "done":
                    stream_usage = chunk.usage
                    reasoning_details = chunk.reasoning_details

            msg: dict = {"role": "assistant", "content": full_content or None}
            if reasoning_field and reasoning_text:
                msg[reasoning_field] = reasoning_text
            if reasoning_details:
                msg["reasoning_details"] = reasoning_details
            self.plan_memory.add_assistant_message(msg)
            if stream_usage:
                self.plan_memory.update_usage(stream_usage)

            parsed = parse_planner_response(full_content)

            if reasoning_text and on_event:
                on_event("Plan", "Thinking", reasoning_text)
            if full_content and on_event:
                on_event("Plan", "Content", full_content)

            if parsed["type"] == "plan":
                if on_event:
                    on_event("Plan", "Plan", f"{len(parsed['steps'])} steps: " + ", ".join(s["name"] for s in parsed["steps"]))
                return parsed
            if parsed["type"] == "clarification":
                question = parsed["question"]
                if on_clarity is None:
                    break
                answer = await on_clarity(question)
                if on_event:
                    on_event("Plan", "Clarify", f"Q: {question}")
                    on_event("Plan", "ClarifyAnswer", answer)
                self.plan_memory.add_user_message(answer)
                continue

        if parsed is None or parsed["type"] != "plan":
            fallback = parse_planner_response(full_content or task_prompt)
            return fallback
        return parsed

    async def _executor_stream(
        self,
        plan_xml: dict,
        on_event: Callable[[str, str, str], None] | None,
        max_iterations=20,
    ):
        plan = format_plan_xml(plan_xml)
        self.executor_memory.add_user_message(plan)

        accumulated_content = ""

        for i in range(max_iterations):
            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            reasoning_details = None
            tool_calls: dict[int, dict] = {}
            stream_usage = None

            schemas = self.tools.get_schemas() or None
            async for chunk in self.llm.generate_stream(
                self.executor_memory.get_context(), schemas,
            ):
                if chunk.delta_type == "text":
                    if on_event:
                        on_event("Executor", "TextDelta", chunk.text)
                    full_content += chunk.text
                elif chunk.delta_type == "reasoning":
                    if not reasoning_field:
                        reasoning_field = chunk.reasoning_field
                    if on_event:
                        on_event("Executor", "ReasoningDelta", chunk.text)
                    reasoning_text += chunk.text
                elif chunk.delta_type == "tool_call":
                    tc = tool_calls.setdefault(chunk.tool_index, {
                        "id": "", "function": {"name": "", "arguments": ""}
                    })
                    tc["id"] += chunk.tool_id
                    tc["function"]["name"] += chunk.tool_name
                    tc["function"]["arguments"] += chunk.tool_args
                elif chunk.delta_type == "done":
                    stream_usage = chunk.usage
                    reasoning_details = chunk.reasoning_details

            msg: dict = {"role": "assistant", "content": full_content or None}
            if reasoning_field and reasoning_text:
                msg[reasoning_field] = reasoning_text
            if reasoning_details:
                msg["reasoning_details"] = reasoning_details
            if tool_calls:
                msg["tool_calls"] = [
                    {"id": tc["id"], "type": "function", "function": tc["function"]}
                    for tc in tool_calls.values()
                ]
            self.executor_memory.add_assistant_message(msg)
            if stream_usage:
                self.executor_memory.update_usage(stream_usage)

            if full_content:
                accumulated_content += full_content
                if on_event:
                    on_event("Executor", "Content", full_content)

            done_parsed = None
            if is_executor_done(accumulated_content):
                done_parsed = parse_executor_response(accumulated_content)
                if on_event:
                    on_event("Executor", "Done", done_parsed["done_reason"])
                return done_parsed

            if not tool_calls:
                continue

            for tc in tool_calls.values():
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("Executor", "Tool Call", f"{name}({args})")
                result = self.tools.execute(name, args)
                self.executor_memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("Executor", "Tool Result", result)

        return parse_executor_response(accumulated_content)

    async def _summarize_stream(
        self,
        task_prompt: str,
        plan_dict: dict,
        execution: dict,
        on_event: Callable[[str, str, str], None] | None,
    ) -> str:

        plan_xml = format_plan_xml(plan_dict)
        self.summary_memory.add_user_message(
            f"Original task:\n{task_prompt}\n\n"
            f"Plan:\n{plan_xml}\n\n"
            f"Execution report:\n"
            f"  Status: {execution['status']}\n"
            f"  Done reason: {execution['done_reason']}\n"
            f"  Detail: {execution['done_detail']}\n"
            f"  Steps:\n" +
            "\n".join(
                f"    [{s['status']}] {s['action']} -> {s['result'][:200]}"
                for s in execution["steps"]
            )
        )

        full_content = ""
        reasoning_text = ""
        reasoning_field = ""
        reasoning_details = None
        stream_usage = None

        async for chunk in self.llm.generate_stream(
            self.summary_memory.get_context(), tools=None,
        ):
            if chunk.delta_type == "text":
                if on_event:
                    on_event("Summary", "TextDelta", chunk.text)
                full_content += chunk.text
            elif chunk.delta_type == "reasoning":
                if not reasoning_field:
                    reasoning_field = chunk.reasoning_field
                if on_event:
                    on_event("Summary", "ReasoningDelta", chunk.text)
                reasoning_text += chunk.text
            elif chunk.delta_type == "done":
                stream_usage = chunk.usage
                reasoning_details = chunk.reasoning_details

        msg: dict = {"role": "assistant", "content": full_content or None}
        if reasoning_field and reasoning_text:
            msg[reasoning_field] = reasoning_text
        if reasoning_details:
            msg["reasoning_details"] = reasoning_details
        self.summary_memory.add_assistant_message(msg)
        if stream_usage:
            self.summary_memory.update_usage(stream_usage)

        if reasoning_text and on_event:
            on_event("Summary", "Thinking", reasoning_text)

        parsed = parse_summarizer_response(full_content)
        if on_event:
            on_event("Summary", "Summary", f"{parsed['status']} — {parsed['goal_achieved']}")

        lines = [f"[{parsed['status']}] Goal achieved: {parsed['goal_achieved']}"]
        if parsed["key_outputs"]:
            lines.append("Key outputs:")
            lines.extend(f"  - {o}" for o in parsed["key_outputs"])
        if parsed["issues"]:
            lines.append(f"Issues: {parsed['issues']}")
        if parsed["next_steps"]:
            lines.append(f"Next steps: {parsed['next_steps']}")

        return "\n".join(lines)

    async def _executor(
        self,
        plan_xml: dict,
        on_event: Callable[[str, str, str], None] | None,
        max_iterations = 20,
    ):
        plan = format_plan_xml(plan_xml)
        self.executor_memory.add_user_message(plan)

        accumulated_content = ""

        for i in range(max_iterations):
            schemas = self.tools.get_schemas() or None
            response = await self.llm.generate(
                self.executor_memory.get_context(), schemas,
            )
            self.executor_memory.add_assistant_message(response.message_raw)
            self.executor_memory.update_usage(response.usage)
            msg = response.message_raw

            reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
            if reasoning and on_event:
                on_event("Executor", "Thinking", reasoning)

            tool_calls = msg.get("tool_calls", [])
            for tc in tool_calls:
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("Executor", "Tool Call", f"{name}({args})")

            content = msg.get("content", "")
            if content:
                accumulated_content += content
                if on_event:
                    on_event("Executor", "Content", content)
            if is_executor_done(accumulated_content):
                if on_event:
                    done = parse_executor_response(accumulated_content)
                    on_event("Executor", "Done", done["done_reason"])
                break

            if not tool_calls:
                continue

            for tc in tool_calls:
                result = self.tools.execute(tc["function"]["name"], tc["function"]["arguments"])
                self.executor_memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("Executor", "Tool Result", result)

        return parse_executor_response(accumulated_content)
    
    async def _summarize(
        self,
        task_prompt: str,
        plan_dict: dict,
        execution: dict,
        on_event: Callable[[str, str, str], None] | None,
    ) -> str:

        plan_xml = format_plan_xml(plan_dict)
        self.summary_memory.add_user_message(
            f"Original task:\n{task_prompt}\n\n"
            f"Plan:\n{plan_xml}\n\n"
            f"Execution report:\n"
            f"  Status: {execution['status']}\n"
            f"  Done reason: {execution['done_reason']}\n"
            f"  Detail: {execution['done_detail']}\n"
            f"  Steps:\n" +
            "\n".join(
                f"    [{s['status']}] {s['action']} -> {s['result'][:200]}"
                for s in execution["steps"]
            )
        )

        response = await self.llm.generate(
            self.summary_memory.get_context(), tools=None,
        )
        self.summary_memory.add_assistant_message(response.message_raw)
        self.summary_memory.update_usage(response.usage)

        msg = response.message_raw
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
        if reasoning and on_event:
            on_event("Summary", "Thinking", reasoning)

        parsed = parse_summarizer_response(msg.get("content", ""))
        if on_event:
            on_event("Summary", "Summary", f"{parsed['status']} — {parsed['goal_achieved']}")

        lines = [f"[{parsed['status']}] Goal achieved: {parsed['goal_achieved']}"]
        if parsed["key_outputs"]:
            lines.append("Key outputs:")
            lines.extend(f"  - {o}" for o in parsed["key_outputs"])
        if parsed["issues"]:
            lines.append(f"Issues: {parsed['issues']}")
        if parsed["next_steps"]:
            lines.append(f"Next steps: {parsed['next_steps']}")

        return "\n".join(lines)




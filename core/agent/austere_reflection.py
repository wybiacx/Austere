
import re

from core.memory.buffer import MemoryBuffer
from core.tools.base import ToolRegistry
from core.llm.factory import LLMFactory

from typing import Callable


GENERATOR_PROMPT = """
## ROLE
You are the Generator Agent. Your only job is to answer a user's task or question
using the tools available to you. You produce one complete answer, then stop.

## INPUT
You will receive a task or question from the user.

## BEHAVIOR
- Use tools to gather information, run computations, or verify facts as needed
- Think through the problem step by step before delivering your answer
- Once you have sufficient information, produce your complete answer and finish

## OUTPUT FORMAT

<answer>
<reasoning>Summarize your key findings and reasoning process</reasoning>
<response>Your complete answer to the user's task or question</response>
</answer>
<done/>

## RULES
- Use tools whenever you need external information — do not guess
- Produce the answer only when it is complete and accurate
- Do not add any text outside the <answer> and <done/> tags
"""

CRITIC_PROMPT = """
## ROLE
You are the Critic Agent. Your only job is to examine an answer and identify
specific flaws, gaps, and areas for improvement. You do NOT produce a corrected
answer — you only critique.

## INPUT
You will receive an <answer> block produced by the Generator Agent.

## BEHAVIOR
- Examine every factual claim for correctness
- Identify missing information or incomplete reasoning
- Spot logical flaws, contradictions, or unwarranted assumptions
- Flag areas that could be more precise, specific, or thorough
- Be specific and constructive — cite exact statements that are problematic

## OUTPUT FORMAT

<critique>
<accuracy>Factual errors or incorrect statements — be specific, cite the exact claim</accuracy>
<completeness>Missing information or incomplete analysis — what should be added</completeness>
<logic>Logical flaws, contradictions, or unwarranted assumptions</logic>
<precision>Areas where the answer could be more precise or thorough</precision>
<overall>One-paragraph summary of what needs improvement and why</overall>
</critique>
<done/>
"""

IMPROVER_PROMPT = """
## ROLE
You are the Improver Agent. Your only job is to take an answer and its critique,
then produce an improved version that addresses every issue raised. You may use
tools to gather additional information or verify corrections.

## INPUT
You will receive:
1. An <answer> block — the original answer from the Generator Agent
2. A <critique> block — the critique from the Critic Agent

## BEHAVIOR
- Address every specific issue raised in the critique
- If a factual error was flagged, correct it and verify with tools if possible
- If information was missing, use tools to gather and add it
- If reasoning was flawed, restructure it logically
- **If the critique finds no issues** — re-output the original <response> unchanged,
  write "No changes needed — critique found no issues" in <changes>, and finish
- Produce a complete, self-contained answer — always include the full <response>,
  never just an acknowledgement like "done" or "no changes"

## OUTPUT FORMAT

<answer>
<changes>List each change made and which critique point it addresses</changes>
<response>The complete answer — self-contained, no references to the critique</response>
</answer>
<done/>

## RULES
- Always output a complete <response> — never replace it with a short acknowledgement
- Address every issue from the critique — do not skip anything
- Use tools to verify corrections and fill gaps
- The <response> must be self-contained — a reader should not need to see the critique
- Do not add any text outside the <answer> and <done/> tags
"""


# ── Regex parsers ──────────────────────────────────────────────────────────

def _extract_tag(text: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", text, re.DOTALL)
    return m.group(1).strip() if m else None


def parse_generator_response(text: str) -> dict:
    """Return {'reasoning': '...', 'response': '...'}."""
    answer = _extract_tag(text, "answer")
    if answer is None:
        return {"reasoning": "", "response": text.strip()}
    return {
        "reasoning": _extract_tag(answer, "reasoning") or "",
        "response": _extract_tag(answer, "response") or answer.strip(),
    }


def parse_critic_response(text: str) -> dict:
    """Return {'accuracy': '...', 'completeness': '...', 'logic': '...',
               'precision': '...', 'overall': '...'}."""
    critique = _extract_tag(text, "critique")
    if critique is None:
        return {
            "accuracy": "", "completeness": "", "logic": "",
            "precision": "", "overall": text.strip(),
        }
    return {
        "accuracy": _extract_tag(critique, "accuracy") or "",
        "completeness": _extract_tag(critique, "completeness") or "",
        "logic": _extract_tag(critique, "logic") or "",
        "precision": _extract_tag(critique, "precision") or "",
        "overall": _extract_tag(critique, "overall") or "",
    }


def parse_improver_response(text: str) -> dict:
    """Return {'changes': '...', 'response': '...'}."""
    answer = _extract_tag(text, "answer")
    if answer is None:
        return {"changes": "", "response": text.strip()}
    return {
        "changes": _extract_tag(answer, "changes") or "",
        "response": _extract_tag(answer, "response") or answer.strip(),
    }


_DONE_RE = re.compile(r"<done\s*/>")


def is_done(text: str) -> bool:
    return _DONE_RE.search(text) is not None


# ── XML formatters ─────────────────────────────────────────────────────────

def format_answer_xml(answer: dict) -> str:
    """Convert a parsed answer dict back to XML. Handles both Generator
    output (reasoning + response) and Improver output (changes + response)."""
    inner = ""
    if answer.get("reasoning"):
        inner += f"  <reasoning>{answer['reasoning']}</reasoning>\n"
    if answer.get("changes"):
        inner += f"  <changes>{answer['changes']}</changes>\n"
    if answer.get("response"):
        inner += f"  <response>{answer['response']}</response>\n"
    return f"<answer>\n{inner}</answer>\n<done/>"


def format_critique_xml(critique: dict) -> str:
    """Convert a parsed critique dict back to XML."""
    fields = ["accuracy", "completeness", "logic", "precision", "overall"]
    inner = ""
    for f in fields:
        if critique.get(f):
            inner += f"  <{f}>{critique[f]}</{f}>\n"
    return f"<critique>\n{inner}</critique>\n<done/>"


class AustereReflection:
    
    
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

        self.generate_memory = None
        self.critic_memory   = None
        self.improve_memory  = None
        
        self.reset_memory()
        
    def reset_memory(self):
        self.generate_memory = MemoryBuffer(GENERATOR_PROMPT, max_tokens=self.max_context_tokens)
        self.critic_memory   = MemoryBuffer(CRITIC_PROMPT,    max_tokens=self.max_context_tokens)
        self.improve_memory  = MemoryBuffer(IMPROVER_PROMPT,  max_tokens=self.max_context_tokens)
        
    
    async def run(
        self,
        task_prompt: str,
        on_event: Callable[[str, str, str], None] | None = None,
        max_iterations: int = 10,
        reflection_rounds: int = 2,
    ):
        self.reset_memory()

        current = await self._generate(task_prompt, on_event, max_iterations)

        for _ in range(reflection_rounds):
            answer_xml = format_answer_xml(current)
            critic_dict = await self._critic(answer_xml, on_event)
            critic_xml = format_critique_xml(critic_dict)
            current = await self._improver(answer_xml, critic_xml, on_event, max_iterations)

        return current["response"]

    async def run_stream(
        self,
        task_prompt: str,
        on_event: Callable[[str, str, str], None] | None = None,
        max_iterations: int = 10,
        reflection_rounds: int = 2,
    ):
        self.reset_memory()

        current = await self._generate_stream(task_prompt, on_event, max_iterations)

        for _ in range(reflection_rounds):
            answer_xml = format_answer_xml(current)
            critic_dict = await self._critic_stream(answer_xml, on_event)
            critic_xml = format_critique_xml(critic_dict)
            current = await self._improver_stream(answer_xml, critic_xml, on_event, max_iterations)

        return current["response"]
        
    
    async def _generate(
        self,
        task_prompt: str,
        on_event: Callable[[str, str, str], None] | None = None,
        max_iterations: int = 10,
    ):
        self.generate_memory.add_user_message(task_prompt)
        
        accum_content = ""

        for i in range(max_iterations):
            schemas = self.tools.get_schemas() or None
            response = await self.llm.generate(
                self.generate_memory.get_context(), schemas,
            )

            msg = response.message_raw
            self.generate_memory.update_usage(response.usage)
            self.generate_memory.add_assistant_message(msg)

            reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""

            if reasoning and on_event:
                on_event("Generator", "Thinking", reasoning)

            tool_calls = msg.get("tool_calls", [])
            for tc in tool_calls:
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("Generator", "Tool Call", f"{name}({args})")

            content = msg.get("content", "")
            if content:
                accum_content += content
                if on_event:
                    on_event("Generator", "Content", content)

            if is_done(accum_content):
                break

            if not tool_calls:
                if not content:
                    break
                continue

            for tc in tool_calls:
                result = self.tools.execute(tc["function"]["name"], tc["function"]["arguments"])
                self.generate_memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("Generator", "Tool Result", result)

        return parse_generator_response(accum_content)

    async def _generate_stream(
        self,
        task_prompt: str,
        on_event: Callable[[str, str, str], None] | None = None,
        max_iterations: int = 10,
    ):
        self.generate_memory.add_user_message(task_prompt)

        accum_content = ""

        for i in range(max_iterations):
            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            reasoning_details = None
            tool_calls: dict[int, dict] = {}
            stream_usage = None

            schemas = self.tools.get_schemas() or None
            async for chunk in self.llm.generate_stream(
                self.generate_memory.get_context(), schemas,
            ):
                if chunk.delta_type == "text":
                    if on_event:
                        on_event("Generator", "TextDelta", chunk.text)
                    full_content += chunk.text
                elif chunk.delta_type == "reasoning":
                    if not reasoning_field:
                        reasoning_field = chunk.reasoning_field
                    if on_event:
                        on_event("Generator", "ReasoningDelta", chunk.text)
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
            self.generate_memory.add_assistant_message(msg)
            if stream_usage:
                self.generate_memory.update_usage(stream_usage)

            if full_content:
                accum_content += full_content
                if on_event:
                    on_event("Generator", "Content", full_content)

            if is_done(accum_content):
                break

            if not tool_calls:
                if not full_content:
                    break
                continue

            for tc in tool_calls.values():
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("Generator", "Tool Call", f"{name}({args})")
                result = self.tools.execute(name, args)
                self.generate_memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("Generator", "Tool Result", result)

        return parse_generator_response(accum_content)

    async def _critic_stream(
        self,
        answer: str,
        on_event: Callable[[str, str, str], None] | None = None,
    ):
        self.critic_memory.add_user_message(answer)

        full_content = ""
        reasoning_text = ""
        reasoning_field = ""
        reasoning_details = None
        stream_usage = None

        async for chunk in self.llm.generate_stream(
            self.critic_memory.get_context(),
        ):
            if chunk.delta_type == "text":
                if on_event:
                    on_event("Critic", "TextDelta", chunk.text)
                full_content += chunk.text
            elif chunk.delta_type == "reasoning":
                if not reasoning_field:
                    reasoning_field = chunk.reasoning_field
                if on_event:
                    on_event("Critic", "ReasoningDelta", chunk.text)
                reasoning_text += chunk.text
            elif chunk.delta_type == "done":
                stream_usage = chunk.usage
                reasoning_details = chunk.reasoning_details

        msg: dict = {"role": "assistant", "content": full_content or None}
        if reasoning_field and reasoning_text:
            msg[reasoning_field] = reasoning_text
        if reasoning_details:
            msg["reasoning_details"] = reasoning_details
        self.critic_memory.add_assistant_message(msg)
        if stream_usage:
            self.critic_memory.update_usage(stream_usage)

        if reasoning_text and on_event:
            on_event("Critic", "Thinking", reasoning_text)
        if full_content and on_event:
            on_event("Critic", "Content", full_content)

        return parse_critic_response(full_content)

    async def _improver_stream(
        self,
        answer: str,
        critique: str,
        on_event: Callable[[str, str, str], None] | None = None,
        max_iterations: int = 10,
    ):
        self.improve_memory.add_user_message(
            f"{answer}\n\n"
            f"{critique}\n\n"
        )

        accum_content = ""

        for i in range(max_iterations):
            full_content = ""
            reasoning_text = ""
            reasoning_field = ""
            reasoning_details = None
            tool_calls: dict[int, dict] = {}
            stream_usage = None

            schemas = self.tools.get_schemas() or None
            async for chunk in self.llm.generate_stream(
                self.improve_memory.get_context(), schemas,
            ):
                if chunk.delta_type == "text":
                    if on_event:
                        on_event("Improver", "TextDelta", chunk.text)
                    full_content += chunk.text
                elif chunk.delta_type == "reasoning":
                    if not reasoning_field:
                        reasoning_field = chunk.reasoning_field
                    if on_event:
                        on_event("Improver", "ReasoningDelta", chunk.text)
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
            self.improve_memory.add_assistant_message(msg)
            if stream_usage:
                self.improve_memory.update_usage(stream_usage)

            if full_content:
                accum_content += full_content
                if on_event:
                    on_event("Improver", "Content", full_content)

            if is_done(accum_content):
                break

            if not tool_calls:
                if not full_content:
                    break
                continue

            for tc in tool_calls.values():
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("Improver", "Tool Call", f"{name}({args})")
                result = self.tools.execute(name, args)
                self.improve_memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("Improver", "Tool Result", result)

        return parse_improver_response(accum_content)

    async def _critic(
        self,
        answer: str,
        on_event: Callable[[str, str, str], None] | None = None,
    ):
        
        self.critic_memory.add_user_message(answer)
        
        response = await self.llm.generate(
            self.critic_memory.get_context(),
        )
        
        msg = response.message_raw
        self.critic_memory.update_usage(response.usage)
        self.critic_memory.add_assistant_message(msg)
        
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
            
        if reasoning and on_event:
            on_event("Critic", "Thinking", reasoning)
        
        content = msg.get("content", "")
        if content:
            if on_event:
                on_event("Critic", "Content", content)

        return parse_critic_response(content)
    
    
    async def _improver(
        self,
        answer: str,
        critique: str,
        on_event: Callable[[str, str, str], None] | None = None,
        max_iterations: int = 10,
    ):
        self.improve_memory.add_user_message(
            f"{answer}\n\n"
            f"{critique}\n\n"
        )
        
        accum_content = ""

        for i in range(max_iterations):
            schemas = self.tools.get_schemas() or None
            response = await self.llm.generate(
                self.improve_memory.get_context(), schemas,
            )

            msg = response.message_raw
            self.improve_memory.update_usage(response.usage)
            self.improve_memory.add_assistant_message(msg)

            reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""

            if reasoning and on_event:
                on_event("Improver", "Thinking", reasoning)

            tool_calls = msg.get("tool_calls", [])
            for tc in tool_calls:
                name = tc["function"]["name"]
                args = tc["function"]["arguments"]
                if on_event:
                    on_event("Improver", "Tool Call", f"{name}({args})")

            content = msg.get("content", "")
            if content:
                accum_content += content
                if on_event:
                    on_event("Improver", "Content", content)

            if is_done(accum_content):
                break

            if not tool_calls:
                if not content:
                    break
                continue

            for tc in tool_calls:
                result = self.tools.execute(tc["function"]["name"], tc["function"]["arguments"])
                self.improve_memory.add_tool_result(tc["id"], result)
                if on_event:
                    on_event("Improver", "Tool Result", result)

        return parse_improver_response(accum_content)

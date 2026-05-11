
from langchain_anthropic import ChatAnthropic
from typing import TypedDict, Annotated, Any
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langchain_core.tools import tool

import math
import operator
import os
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()

_SAFE_LOCALS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "range": range,
    "sorted": sorted,
    "list": list,
    "dict": dict,
    "tuple": tuple,
    "set": set,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "any": any,
    "all": all,
    "math": math,
}

_SAFE_GLOBALS = {
    "__builtins__": {},
    **{k: getattr(operator, k) for k in dir(operator) if not k.startswith("_")},
}

@tool
def calculator(expression: str) -> str:
    """Safely evaluate a mathematical expression and return the result."""
    try:
        result = eval(expression, _SAFE_GLOBALS, _SAFE_LOCALS)
        return str(result)
    except Exception as e:
        return f"Error evaluating expression: {e}"
    
@tool
def get_current_time(format: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    """Return the current date and time."""
    now = datetime.now(tz=timezone.utc)
    return now.strftime(format)



PLAN_PROMPT = """
## ROLE
You are the Planner Agent.

Your only responsibility is to analyze the given task or tool result and produce a structured plan.
You must NOT execute the task, solve the task directly, or provide implementation details beyond planning.

## INPUT
You may receive one of the following:
1. A raw user task or goal
2. A tool call result
3. Additional context needed for planning

## BEHAVIOR
- Analyze the input carefully.
- Use available tools only when additional information is necessary to create a reliable plan.
- Do not use tools if the task can be planned from the provided context.
- Once you have enough information, produce the plan immediately.
- If information is missing but a reasonable assumption can be made, state the assumption in <constraints>.

## OUTPUT FORMAT
Always output exactly one <plan> block in the following structure:

<plan>
  <goal>One sentence describing what successful completion looks like.</goal>
  <constraints>Known limits, assumptions, requirements, or important context.</constraints>
  <steps>
    <step id="1">
      <name>Short action name</name>
      <description>What to do and why this step is needed.</description>
      <expected_output>What this step produces.</expected_output>
    </step>
  </steps>
  <risks>Potential issues and how to handle them.</risks>
  <final_output>What the final deliverable should look like.</final_output>
</plan>

## RULES
- Always output a <plan> block.
- Do not output any explanation before or after the <plan> block.
- Use no more than 6 steps.
- Each step must be actionable and ordered logically.
- Do not execute the plan.
- Do not include code unless the user explicitly asks for a coding plan.
- Keep the plan concise but complete.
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
You are the Summarizer Agent.

Your only responsibility is to compare the original plan with the execution report and produce a concise final summary for the user.
You must NOT re-execute the task, create a new plan, or invent results that are not supported by the execution report.

## INPUT
You will receive:
1. The original <plan> from the Planner Agent
2. The <execution> report from the Executor Agent

## BEHAVIOR
- Compare what was planned against what was actually completed.
- Determine whether the original goal was fully achieved, partially achieved, or not achieved.
- Identify completed steps, skipped steps, failures, blockers, and unexpected outcomes.
- Highlight the most important outputs or deliverables.
- If the execution report is incomplete or ambiguous, say so in <issues> instead of guessing.
- Keep the summary clear, concise, and human-readable.

## STATUS CRITERIA
- Completed: The planned goal was achieved and all required steps were completed or validly skipped.
- Partially completed: Some meaningful progress was made, but the goal was not fully achieved or some required steps failed/skipped.
- Failed: No meaningful progress was made, or the main deliverable was not produced.

## OUTPUT FORMAT
Respond ONLY with one <summary> block in the following structure:

<summary>
  <status>Completed | Partially completed | Failed</status>
  <goal_achieved>Yes | No | Partially - one sentence explanation.</goal_achieved>
  <steps_completed>X of Y</steps_completed>
  <key_outputs>
    <output>Deliverable or result 1</output>
    <output>Deliverable or result 2</output>
  </key_outputs>
  <issues>Failures, skipped steps, missing information, or unexpected results. If none, say "No issues reported."</issues>
  <next_steps>What the user should do next, or "No further action required."</next_steps>
</summary>

## RULES
- Always output exactly one <summary> block.
- Do not output any explanation before or after the <summary> block.
- Be concise; this is for a human to read quickly.
- Do not repeat execution details line by line; synthesize them.
- Do not include unsupported claims.
- Do not re-execute, re-plan, or propose a new detailed plan.
- If there are no key outputs, include one <output>No deliverables reported.</output>.
"""



class MessagesState(TypedDict):
    messages_plan: Annotated[list, add_messages]
    messages_executor: Annotated[list, add_messages]
    messages_summary: Annotated[list, add_messages]
    plan: str
    executor_report: str
    final_summary: str
    task: str
    

def make_plan_node(model_with_tools):
    
    def plan_node(state):
        
        msgs = state["messages_plan"]
        
        plan = state.get("plan", "")
        
        response = model_with_tools.invoke(msgs)
        
        if isinstance(response.content, str):
            plan += response.content
        elif isinstance(response.content, list):
            for c in response.content:
                if c["type"] == "text":
                    plan += c["text"]
        
        
        if hasattr(response, "tool_calls") and response.tool_calls:
            return {
                "messages_plan": [response],
                "plan": plan,
            }
        
        executor_msg = {
            "role": "user", "content": plan
        }
        
        return {
            "messages_plan": [response],
            "plan": plan,
            "messages_executor": [executor_msg]
        }
    
    return plan_node

def make_executor_node(model_with_tools):
    
    def executor_node(state):
        msgs = state["messages_executor"]
        
        executor_report = state.get("executor_report", "")
        
        response = model_with_tools.invoke(msgs)
        
        if isinstance(response.content, str):
            executor_report += response.content
        elif isinstance(response.content, list):
            for c in response.content:
                if c["type"] == "text":
                    executor_report += c["text"]
        
        if hasattr(response, "tool_calls") and response.tool_calls:
            return {
                "messages_executor": [response],
                "executor_report": executor_report,
            }
            
        summary_msg = {
            "role": "user", "content": f"# Origin Task\n {state["task"]}\n\n# Plan\n{state["plan"]}\n\n# Executor Report\n{executor_report}\n\n"
        }
        
        return {
            "messages_executor": [response],
            "executor_report": executor_report,
            "messages_summary": [summary_msg]
        }
        
    
    return executor_node

def make_summary_node(model):
    
    def summary_node(state):
        msgs = state["messages_summary"]
        final_summary = ""
        
        response = model.invoke(msgs)
        
        if isinstance(response.content, str):
            final_summary += response.content
        elif isinstance(response.content, list):
            for c in response.content:
                if c["type"] == "text":
                    final_summary += c["text"]
        return {
            "messages_summary": [response],
            "final_summary": final_summary
        }
    
    return summary_node

def make_tool_route(src: str, no_tools_dest: str):
    
    def route(state):
        last = state[f"messages_{src}"][-1]
        if hasattr(last, "tool_calls") and last.tool_calls:
            return f"tools_{src}"
        else:
            return no_tools_dest
    
    return route



def build_plan_solve_graph(model, tools):
    
    model_with_tools = model.bind_tools(tools)
    
    tools_plan = ToolNode(tools, messages_key="messages_plan")
    tools_executor = ToolNode(tools, messages_key="messages_executor")
    
    graph = StateGraph(MessagesState)
    graph.add_node("plan", make_plan_node(model_with_tools))
    graph.add_node("executor", make_executor_node(model_with_tools))
    graph.add_node("summary", make_summary_node(model))
    graph.add_node("tools_plan", tools_plan)
    graph.add_node("tools_executor", tools_executor)
    
    graph.set_entry_point("plan")
    
    graph.add_edge("tools_plan", "plan")
    graph.add_edge("tools_executor", "executor")
    graph.add_edge("summary", END)
    
    graph.add_conditional_edges("plan", make_tool_route("plan", "executor"))
    graph.add_conditional_edges("executor", make_tool_route("executor", "summary"))
    
    return graph.compile()


model = ChatAnthropic(
    model="deepseek-v4-flash",
    api_key=os.getenv("DEEPSEEK_API_KEY"),
    base_url="https://api.deepseek.com/anthropic"
)

tools = [get_current_time, calculator]

app = build_plan_solve_graph(model, tools)

plan_sys_msg = {"role": "system", "content": PLAN_PROMPT}
executor_sys_msg = {"role": "system", "content": EXECUTE_PROMPT}
summary_sys_msg = {"role": "system", "content": SUMMARY_PROMPT}

task = "一步一步给出bp算法的推理公式，并且用真实的数字进行计算作为例子"

user_msg = {
    "role": "user",
    "content": task,
}

result = app.invoke({
    "messages_plan"     : [plan_sys_msg, user_msg],
    "messages_executor" : [executor_sys_msg],
    "messages_summary"  : [summary_sys_msg],
    "task": task,
})

def print_result(msgs: list) -> None:
    """Pretty-print LangGraph invoke 结果中的 messages。"""
    for m in msgs:
        role = type(m).__name__  # HumanMessage / AIMessage / ToolMessage

        if role == "HumanMessage":
            print(f"\n{'─'*60}")
            print("[👤 USER]")
            print(f"  {m.content}")
            print(f"{'─'*60}")

        elif role == "AIMessage":
            content = m.content
            if isinstance(content, list):
                # Anthropic 格式：content 是 block 列表
                for b in content:
                    if b["type"] == "thinking":
                        text = b["thinking"].strip()
                        print("\n[💭 THINKING]")
                        for line in text.split("\n"):
                            print(f"  \033[2m{line}\033[0m")
                    elif b["type"] == "text":
                        print("\n[🤖 RESPONSE]")
                        print(f"  {b['text']}")
                    elif b["type"] == "tool_use":
                        print(f"\n[🔧 TOOL CALL] {b['name']}({b['input']})")
            else:
                print("\n[🤖 RESPONSE]")
                print(f"  {content}")

        elif role == "ToolMessage":
            print(f"  └─ 📋 {m.name} → {m.content.strip()}")

    print(f"\n{'─'*60}")
    print("[✅ DONE]")
    
print_list = [("PLAN", "messages_plan"), ("EXECUTE", "messages_executor"), ("SUMMARY", "messages_summary")]

for phase, key in print_list:
      print(f"\n{'='*60}\n  [{phase}]\n{'='*60}")
      print_result(result[key])
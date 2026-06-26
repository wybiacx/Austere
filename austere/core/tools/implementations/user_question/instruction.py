from __future__ import annotations

ASK_USER_QUESTION_PRIORITY = 63

_ASK_USER_QUESTION_GUIDANCE = """\
ask_user_question usage:
- Call ask_user_question only when the user must decide a preference, constraint,
  priority, risk tolerance, or acceptance criterion that cannot be inferred from
  the repository, tools, documentation, or conversation.
- Do not ask the user to confirm facts you can inspect with read-only tools.
- Ask at most 4 questions per call. Each question must be single-choice or
  multiple-choice with at least 2 concrete options.
- The UI always adds a final custom-response option; do not include a custom
  or "other" option yourself.
- Use the optional `why` parameter to briefly explain why the answer affects
  the task, so the user understands the trade-off.
- Prefer Socratic questions that surface real decisions: intent, constraints,
  priorities, risk tolerance, or acceptance criteria.
- In plan mode, use ask_user_question for clarification before finalizing a plan;
  in execution mode, use it when blocked on an ambiguous decision."""


def ask_user_question_instruction(*, priority: int = ASK_USER_QUESTION_PRIORITY):
    from austere.core.instructions.model import InstructionSource

    return InstructionSource(
        name="ask_user_question",
        content=_ASK_USER_QUESTION_GUIDANCE,
        priority=priority,
        source="runtime.ask_user_question",
        tags=frozenset({"user_question", "runtime"}),
    )

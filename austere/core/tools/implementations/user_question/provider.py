from __future__ import annotations

from typing import Any

from austere.core.tools.contracts.preview import ToolPreflight
from austere.core.tools.contracts.provider import RiskLevel, ToolCategory
from austere.core.tools.contracts.result import ToolResult
from austere.core.tools.providers.local import LocalToolProvider

ASK_USER_QUESTION_TOOL = "ask_user_question"
ASK_USER_QUESTION_ANSWERS_ARG = "_answers"
ASK_USER_QUESTION_CUSTOM_OPTION_ID = "__custom__"
ASK_USER_QUESTION_DONE_OPTION_ID = "__done__"
ASK_USER_QUESTION_RESERVED_OPTION_IDS = frozenset(
    {ASK_USER_QUESTION_CUSTOM_OPTION_ID, ASK_USER_QUESTION_DONE_OPTION_ID}
)

ASK_USER_QUESTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "The question shown to the user."},
                    "choices": {
                        "type": "array",
                        "minItems": 2,
                        "items": {"type": "string"},
                        "description": "Concrete user-visible choices.",
                    },
                    "multi": {
                        "type": "boolean",
                        "description": "Set true when the user may select multiple choices. Defaults to false.",
                    },
                    "why": {
                        "type": "string",
                        "description": "Optional reason why the answer affects the task.",
                    },
                },
                "required": ["text", "choices"],
                "additionalProperties": False,
            },
        },
        "metadata": {
            "type": "object",
            "description": "Optional source-tracking metadata for the question request.",
        },
    },
    "required": ["questions"],
    "additionalProperties": False,
}


def build_user_question_provider() -> LocalToolProvider:
    provider = LocalToolProvider(provider_name="first_party")
    provider.register(
        name=ASK_USER_QUESTION_TOOL,
        description=(
            "Ask the user one to four structured single-choice or multiple-choice questions. "
            "Use this only when the user must decide a preference, constraint, priority, "
            "risk tolerance, or acceptance criterion that cannot be inferred from context. "
            "The UI will always add a final custom-response option; do not include that "
            "custom option yourself."
        ),
        parameters=ASK_USER_QUESTION_SCHEMA,
        func=ask_user_question,
        risk=RiskLevel.USER_INPUT,
        preflight=preflight_ask_user_question,
        category=ToolCategory.USER_QUESTION,
    )
    return provider


def preflight_ask_user_question(questions: Any, metadata: dict[str, Any] | None = None) -> ToolPreflight:
    message = _validation_error(questions)
    if message:
        return ToolPreflight(tool=ASK_USER_QUESTION_TOOL, status="invalid", message=message)
    return ToolPreflight(tool=ASK_USER_QUESTION_TOOL, status="ok")


def ask_user_question(
    questions: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
    _answers: dict[str, Any] | None = None,
) -> ToolResult:
    questions = normalize_ask_user_questions(questions)
    if not _answers:
        return ToolResult(
            status="error",
            text="ask_user_question requires answers supplied by the frontend.",
        )
    text = _answers_summary(questions, _answers)
    return ToolResult(
        status="ok",
        text=text,
        data={"answers": _answers},
        provider_metadata={"question_count": len(questions)},
    )


def normalize_ask_user_question_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    questions = arguments.get("questions")
    if _validation_error(questions):
        return arguments
    return {**arguments, "questions": normalize_ask_user_questions(questions)}


def planned_tool_arguments(tool_name: str, arguments: Any) -> Any:
    """Decoded call arguments as the tool node plans, journals and observes them."""
    if tool_name == ASK_USER_QUESTION_TOOL and isinstance(arguments, dict):
        return normalize_ask_user_question_arguments(arguments)
    return arguments


def normalize_ask_user_questions(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, question in enumerate(questions, start=1):
        if _is_compact_question(question):
            normalized_question: dict[str, Any] = {
                "id": f"q{index}",
                "question": _nonempty_string(question.get("text")),
                "mode": "multiple" if question.get("multi") is True else "single",
                "options": [
                    {"id": str(option_index), "label": _nonempty_string(choice)}
                    for option_index, choice in enumerate(question.get("choices") or [], start=1)
                ],
            }
            why = _nonempty_string(question.get("why"))
            if why:
                normalized_question["why"] = why
            normalized.append(normalized_question)
        else:
            normalized.append(dict(question))
    return normalized


def _validation_error(questions: Any) -> str:
    if not isinstance(questions, list):
        return "questions must be an array."
    if not 1 <= len(questions) <= 4:
        return "questions must contain between 1 and 4 items."
    seen_question_ids: set[str] = set()
    for index, question in enumerate(questions, start=1):
        if not isinstance(question, dict):
            return f"questions[{index}] must be an object."
        if _is_compact_question(question):
            if not _nonempty_string(question.get("text")):
                return f"questions[{index}].text is required."
            choices = question.get("choices")
            if not isinstance(choices, list) or len(choices) < 2:
                return f"questions[{index}].choices must contain at least 2 items."
            for choice_index, choice in enumerate(choices, start=1):
                if not _nonempty_string(choice):
                    return f"questions[{index}].choices[{choice_index}] must be a non-empty string."
            if "multi" in question and not isinstance(question.get("multi"), bool):
                return f"questions[{index}].multi must be a boolean."
            continue
        question_id = _nonempty_string(question.get("id"))
        if not question_id:
            return f"questions[{index}].id is required."
        if question_id in seen_question_ids:
            return f"questions[{index}].id must be unique."
        seen_question_ids.add(question_id)
        if not _nonempty_string(question.get("question")):
            return f"questions[{index}].question is required."
        if question.get("mode") not in {"single", "multiple"}:
            return f"questions[{index}].mode must be 'single' or 'multiple'."
        options = question.get("options")
        if not isinstance(options, list) or len(options) < 2:
            return f"questions[{index}].options must contain at least 2 items."
        seen_option_ids: set[str] = set()
        for option_index, option in enumerate(options, start=1):
            if not isinstance(option, dict):
                return f"questions[{index}].options[{option_index}] must be an object."
            option_id = _nonempty_string(option.get("id"))
            if not option_id:
                return f"questions[{index}].options[{option_index}].id is required."
            if option_id in ASK_USER_QUESTION_RESERVED_OPTION_IDS:
                return f"questions[{index}].options[{option_index}].id is reserved for UI controls."
            if option_id in seen_option_ids:
                return f"questions[{index}].options[{option_index}].id must be unique."
            seen_option_ids.add(option_id)
            if not _nonempty_string(option.get("label")):
                return f"questions[{index}].options[{option_index}].label is required."
    return ""


def _is_compact_question(question: dict[str, Any]) -> bool:
    return "choices" in question or "text" in question or "multi" in question


def _nonempty_string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _answers_summary(questions: list[dict[str, Any]], answers: dict[str, Any]) -> str:
    lines = ["User answered the questions:"]
    for question in questions:
        question_id = str(question.get("id") or "")
        answer = answers.get(question_id)
        if not isinstance(answer, dict):
            continue
        text = str(answer.get("text") or "").strip()
        if not text:
            continue
        lines.append(f"- {question_id}: {text}")
    return "\n".join(lines) if len(lines) > 1 else "User answered the questions."

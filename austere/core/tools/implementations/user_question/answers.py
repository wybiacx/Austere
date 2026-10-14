"""The `ask_user_question` answer contract, shared by every frontend.

`ask_user_question` only ever sees what a frontend puts in the `_answers`
argument, and `_answers_summary` reads exactly one field of it — `text`. A
frontend that returns the selected option ids without that field hands the
model an empty summary: the user answered and the agent learns nothing.

So the shape lives here, next to the tool, rather than in each adapter. The
terminal question flow builds its answers through `build_question_answer`; any further
frontend gets the contract by calling it too.

The joiner and the custom-answer prefix are **model-side** spellings (design
decision D24): the string they build is fed to the model as a tool result and
persisted into the audit record, so it stays a fixed English constant and never
enters a locale catalog.
"""

from __future__ import annotations

from typing import Any

#: Separator between two selected option labels inside one answer.
ANSWER_JOIN = "; "

#: Marks the free-text part of an answer so the model can tell it apart from a
#: label the tool itself offered.
CUSTOM_ANSWER_PREFIX = "custom: "


def build_answer_text(options: list[dict[str, Any]], selected_ids: list[str], custom: str) -> str:
    """Render selected option ids (+ free text) as the model-facing answer."""
    labels = {str(option.get("id") or "").strip(): str(option.get("label") or "").strip() for option in options}
    parts = [labels.get(option_id, option_id) for option_id in selected_ids if option_id]
    if custom:
        parts.append(f"{CUSTOM_ANSWER_PREFIX}{custom}")
    return ANSWER_JOIN.join(part for part in parts if part)


def build_question_answer(
    question: dict[str, Any],
    selected_ids: list[str],
    custom: str = "",
) -> dict[str, Any]:
    """One entry of the `_answers` mapping, keyed by the question's id.

    `mode` echoes the question so a reader does not have to re-derive it,
    `selected` keeps the option ids (stable across relabeling), `custom` keeps
    the raw free text, and `text` is the only field the tool itself reads.
    """
    multiple = str(question.get("mode") or "single") == "multiple"
    options = [option for option in question.get("options") or () if isinstance(option, dict)]
    ids = list(selected_ids) if multiple else list(selected_ids[:1])
    return {
        "mode": "multiple" if multiple else "single",
        "selected": ids,
        "custom": custom,
        "text": build_answer_text(options, ids, custom),
    }

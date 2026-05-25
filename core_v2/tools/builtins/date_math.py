import json
from datetime import date as date_cls, datetime, timedelta


def _json_result(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def _parse_iso_date(value: str) -> date_cls:
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


def date_math(operation: str, date_value: str, days: int = 0, other_date: str = "") -> str:
    """Perform bounded ISO date calculations.

    Args:
        operation: One of add_days, diff_days, weekday.
        date_value: ISO date or datetime, e.g. 2026-05-16.
        days: Days to add for add_days; absolute value limited to 100,000.
        other_date: Second ISO date/datetime for diff_days.
    """
    if abs(days) > 100_000:
        return "Error: days exceeds 100000"
    try:
        first = _parse_iso_date(date_value)
        if operation == "add_days":
            result_date = first + timedelta(days=days)
            return _json_result({
                "operation": operation,
                "input": first.isoformat(),
                "days": days,
                "result": result_date.isoformat(),
                "weekday": result_date.strftime("%A"),
            })
        if operation == "diff_days":
            if not other_date:
                return "Error: other_date is required for diff_days"
            second = _parse_iso_date(other_date)
            return _json_result({
                "operation": operation,
                "date_value": first.isoformat(),
                "other_date": second.isoformat(),
                "days": (second - first).days,
            })
        if operation == "weekday":
            return _json_result({
                "operation": operation,
                "date": first.isoformat(),
                "weekday": first.strftime("%A"),
                "iso_weekday": first.isoweekday(),
            })
        return "Error: operation must be one of add_days, diff_days, weekday"
    except Exception as exc:
        return f"Error: {exc}"


DATE_MATH_SCHEMA = {
    "type": "object",
    "properties": {
        "operation": {
            "type": "string",
            "description": "Operation: add_days, diff_days, or weekday.",
            "enum": ["add_days", "diff_days", "weekday"],
        },
        "date_value": {
            "type": "string",
            "description": "ISO date or datetime, e.g. 2026-05-16.",
        },
        "days": {
            "type": "integer",
            "description": "Days to add (for add_days). Absolute value capped at 100,000.",
        },
        "other_date": {
            "type": "string",
            "description": "Second ISO date for diff_days.",
        },
    },
    "required": ["operation", "date_value"],
}

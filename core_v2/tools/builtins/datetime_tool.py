from datetime import datetime, timezone


def get_current_time(format: str = "%Y-%m-%d %H:%M:%S %Z") -> str:
    """Return the current date and time."""
    now = datetime.now(tz=timezone.utc)
    return now.strftime(format)


CURRENT_TIME_SCHEMA = {
    "type": "object",
    "properties": {
        "format": {
            "type": "string",
            "description": "Optional strftime format string. Defaults to '%Y-%m-%d %H:%M:%S %Z'.",
        },
    },
}

import logging
import sys
import time
import json
from contextlib import contextmanager
from typing import Optional


class ColoredFormatter(logging.Formatter):
    """ANSI-colored console formatter. Output intended for stderr."""

    COLORS = {
        logging.DEBUG: "\033[36m",
        logging.INFO: "\033[32m",
        logging.WARNING: "\033[33m",
        logging.ERROR: "\033[31m",
        logging.CRITICAL: "\033[35m",
    }
    RESET = "\033[0m"
    DIM = "\033[2m"

    def format(self, record):
        color = self.COLORS.get(record.levelno, "")
        record.levelname_colored = f"{color}{record.levelname}{self.RESET}"
        record.name_colored = f"{self.DIM}{record.name}{self.RESET}"
        return super().format(record)


class JsonFormatter(logging.Formatter):
    """JSON-line formatter for file output."""

    def format(self, record):
        obj = {
            "ts": self.formatTime(record, self.datefmt or "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("agent_name", "iteration", "model", "step", "duration_ms",
                     "prompt_tokens", "completion_tokens"):
            val = getattr(record, key, None)
            if val is not None:
                obj[key] = val
        if record.exc_info and record.exc_info[0]:
            obj["exc"] = self.formatException(record.exc_info)
        return json.dumps(obj, ensure_ascii=False)


def setup_logging(level: int = logging.INFO, log_file: Optional[str] = None):
    """Configure the ``agentic_learn`` logger tree.

    Console handler writes to stderr with ANSI color.  Optional file handler
    writes one JSON object per line.
    """
    root = logging.getLogger("agentic_learn")
    root.setLevel(level)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(ColoredFormatter(
        "%(asctime)s %(levelname_colored)s %(name_colored)s %(message)s",
        datefmt="%H:%M:%S",
    ))
    root.addHandler(console)

    if log_file:
        file_handler = logging.FileHandler(log_file)
        file_handler.setFormatter(JsonFormatter())
        root.addHandler(file_handler)


def get_logger(name: str) -> logging.Logger:
    """Return a logger under the ``agentic_learn.`` namespace."""
    return logging.getLogger(f"agentic_learn.{name}")


class AgentLoggerAdapter(logging.LoggerAdapter):
    """LoggerAdapter that injects agent context into every log record.

    Extra keys set here (e.g. *agent_name*, *model*) appear automatically on
    each record and are picked up by :class:`JsonFormatter`.
    """

    def process(self, msg, kwargs):
        extra = dict(self.extra or {})
        extra.update(kwargs.get("extra", {}))
        kwargs["extra"] = extra
        return msg, kwargs


@contextmanager
def log_step(logger: logging.Logger, step_name: str, **ctx):
    """Sync context manager that logs step start / end with duration in ms."""
    start = time.perf_counter()
    logger.debug(f"{step_name} ...", extra=ctx)
    try:
        yield
    except Exception:
        elapsed = (time.perf_counter() - start) * 1000
        logger.error(f"{step_name} FAILED ({elapsed:.0f}ms)", extra={**ctx, "duration_ms": round(elapsed)})
        raise
    else:
        elapsed = (time.perf_counter() - start) * 1000
        logger.debug(f"{step_name} done ({elapsed:.0f}ms)", extra={**ctx, "duration_ms": round(elapsed)})

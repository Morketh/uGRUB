"""Structured logging configuration for the provisioning CLI."""

from __future__ import annotations

import json
import logging
import sys
from typing import Any, TextIO

LOGGER_NAME = "provisioning"


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialise the record, including any structured ``extra`` payload."""
        payload: dict[str, Any] = {
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, sort_keys=True, default=str)


_RESERVED = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class ConsoleFormatter(logging.Formatter):
    """Human readable formatter used when JSON output is not requested."""

    def format(self, record: logging.LogRecord) -> str:
        """Format ``level message key=value`` for terminal use."""
        extras = []
        for key, value in sorted(record.__dict__.items()):
            if key in _RESERVED or key.startswith("_"):
                continue
            extras.append(f"{key}={value}")
        suffix = " " + " ".join(extras) if extras else ""
        return f"{record.levelname.lower():7s} {record.getMessage()}{suffix}"


def configure(level: str = "warning", structured: bool = False, stream: TextIO | None = None) -> logging.Logger:
    """Configure and return the package logger.

    Args:
        level: Logging level name, for example ``info`` or ``debug``.
        structured: Emit JSON lines instead of human readable text.
        stream: Destination stream, defaults to ``stderr``.

    Returns:
        The configured ``provisioning`` logger.
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(getattr(logging, level.upper(), logging.WARNING))
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if structured else ConsoleFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a child logger of the package logger.

    Args:
        name: Optional dotted suffix, for example ``media.inspect``.

    Returns:
        A logger under the ``provisioning`` namespace.
    """
    if name:
        return logging.getLogger(f"{LOGGER_NAME}.{name}")
    return logging.getLogger(LOGGER_NAME)

"""Logs as one JSON object per line. They carry ids and outcomes, never texts or secrets."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from accessops import __version__

# Django adds the whole request, and the address of a sign-in has a one-time code in it.
_LEFT_OUT = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName", "request"}


class JsonLines(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname.lower(),
            "service": self._service,
            "version": __version__,
            "logger": record.name,
            "message": record.getMessage(),
        }
        line |= {name: value for name, value in vars(record).items() if name not in _LEFT_OUT}
        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False, default=str)


def configuration(service: str, level: str = "INFO") -> dict[str, Any]:
    """For Django and for gunicorn: everything goes to the standard output."""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonLines, "service": service}},
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler",
                "formatter": "json",
                "stream": "ext://sys.stdout",
            }
        },
        "root": {"handlers": ["stdout"], "level": level},
        "loggers": {
            # One line for every call to a service, with its address, is noise.
            "httpx": {"level": "WARNING"},
            "httpcore": {"level": "WARNING"},
            # gunicorn gives this one a handler of its own, which this replaces.
            "gunicorn.error": {"handlers": ["stdout"], "propagate": False},
        },
    }

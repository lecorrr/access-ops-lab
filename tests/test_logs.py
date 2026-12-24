"""One object per line, with ids and without secrets."""

import json
import logging
from typing import Any

from django.test import RequestFactory

from accessops import __version__
from accessops.logs import JsonLines


def written(message: str, *values: object, level: int = logging.INFO, **extra: object) -> Any:
    record = logging.getLogger("accessops.test").makeRecord(
        "accessops.test", level, "x.py", 1, message, values, None, extra=extra
    )
    return json.loads(JsonLines("runner").format(record))


def test_a_line_says_who_speaks_and_carries_its_fields() -> None:
    line = written("a duty is done: %s", "backup", outcome="passed", copies=5)
    assert line.pop("time").endswith("+00:00")
    assert line == {
        "level": "info",
        "service": "runner",
        "version": __version__,
        "logger": "accessops.test",
        "message": "a duty is done: backup",
        "outcome": "passed",
        "copies": 5,
    }


def test_a_field_of_any_type_does_not_break_the_line() -> None:
    assert written("x", why=ValueError("пояснення"))["why"] == "пояснення"
    assert "\n" not in JsonLines("web").format(logging.makeLogRecord({"msg": "two\nlines"}))


def test_an_error_keeps_its_traceback() -> None:
    try:
        raise RuntimeError("broken")
    except RuntimeError as error:
        record = logging.makeLogRecord(
            {"msg": "failed", "exc_info": (type(error), error, error.__traceback__)}
        )
    assert "RuntimeError: broken" in json.loads(JsonLines("web").format(record))["error"]


def test_the_address_of_a_sign_in_is_not_written() -> None:
    request = RequestFactory().get("/oidc/callback/?code=one-time&state=x")
    line = written("Bad Request: %s", request.path, request=request, status_code=400)
    assert line["status_code"] == 400
    assert "one-time" not in json.dumps(line)

"""Every answer leaves one line in the log and one measurement."""

import logging
import secrets
import time
from collections.abc import Callable

from django.http import HttpRequest
from django.http.response import HttpResponseBase
from prometheus_client import Histogram

from accessops.registers.models import DeskUser

log = logging.getLogger("accessops.web")

SECONDS = Histogram(
    "accessops_page_seconds",
    "How long an answer took.",
    ["route", "status"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


class Watched:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        started = time.perf_counter()
        trace = secrets.token_hex(8)
        request.trace = trace  # type: ignore[attr-defined]
        response = self.get_response(request)
        seconds = time.perf_counter() - started
        match = request.resolver_match
        # The name of the route and not the address: an address holds logins.
        route = (match.view_name or "unnamed") if match else "no route"
        SECONDS.labels(route, f"{response.status_code // 100}xx").observe(seconds)
        user = getattr(request, "user", None)
        log.info(
            "answered",
            extra={
                "route": route,
                "method": request.method,
                "status": response.status_code,
                "ms": round(seconds * 1000),
                "login": user.login if isinstance(user, DeskUser) else "",
                "trace": trace,
            },
        )
        response["X-Request-Id"] = trace
        return response

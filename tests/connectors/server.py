"""A small web server on this machine whose answers the tests choose."""

import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass(frozen=True, slots=True)
class Answer:
    status: int = 200
    body: str = "{}"
    headers: Mapping[str, str] = field(default_factory=dict)
    after_seconds: float = 0


@dataclass(slots=True)
class Site:
    url: str
    answers: dict[str, list[Answer]]  # "GET /path" -> what to say, the last one again and again
    asked: list[str] = field(default_factory=list)
    headers: list[Mapping[str, str]] = field(default_factory=list)


@contextmanager
def site(**answers: Answer | list[Answer]) -> Iterator[Site]:
    """`GET_people=Answer(...)` answers `GET /people`."""
    known = {
        name.replace("_", " /", 1).replace("_", "/"): one if isinstance(one, list) else [one]
        for name, one in answers.items()
    }

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked = f"{self.command} {self.path.split('?')[0]}"
            here.asked.append(asked)
            here.headers.append(dict(self.headers))
            queue = here.answers.get(asked, [Answer(404)])
            said = queue.pop(0) if len(queue) > 1 else queue[0]
            time.sleep(said.after_seconds)
            body = said.body.encode()
            self.send_response(said.status)
            for name, value in said.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = answer

        def log_message(self, *_: object) -> None:
            pass

    class Server(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            """A client that has given up waiting is what some tests are about."""
            if not isinstance(sys.exception(), BrokenPipeError):
                super().handle_error(request, client_address)

    server = Server(("127.0.0.1", 0), Handler)
    here = Site(f"http://127.0.0.1:{server.server_address[1]}", known)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield here
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

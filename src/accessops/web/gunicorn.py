"""How gunicorn runs the pages."""

import os

from prometheus_client import start_http_server

from accessops import logs

bind = "0.0.0.0:8000"
# A company of 250 people needs no more than one process, and one process keeps its own numbers.
workers = 1
threads = 8
timeout = 30
graceful_timeout = 20
worker_tmp_dir = "/dev/shm"  # noqa: S108 - a heartbeat file on a slow disk makes workers restart
# Longer than the proxy in front keeps its side, or it meets a closed connection now and then.
keepalive = 75
logconfig_dict = logs.configuration(service=os.environ.get("DESK_SERVICE", "web"))
# Nobody manages this process from inside its container, and there is nowhere to put the socket.
control_socket_disable = True


def post_worker_init(worker: object) -> None:
    # Its own port: the numbers are for the monitoring and not for whoever opens the pages.
    start_http_server(int(os.environ.get("DESK_METRICS_PORT", "9103")))

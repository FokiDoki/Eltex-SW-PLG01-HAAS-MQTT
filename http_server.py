"""HTTP lifecycle wrapper for the Prometheus WSGI application."""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from prometheus_client import make_wsgi_app

from .config import HttpConfig
from .model import RuntimeState
from .prometheus import build_registry


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, _format: str, *args: object) -> None:
        return


class _IPv6Server(WSGIServer):
    address_family = socket.AF_INET6


class MetricsHttpServer:
    """Run the official Prometheus WSGI exporter in a background thread."""

    def __init__(self, config: HttpConfig, state: RuntimeState) -> None:
        metrics_app = make_wsgi_app(build_registry(state))
        metrics_path = config.metrics_path

        def app(
            environ: dict[str, object],
            start_response: Callable[..., object],
        ) -> Iterable[bytes]:
            if environ.get("PATH_INFO") != metrics_path:
                body = b"Not Found\n"
                start_response(
                    "404 Not Found",
                    [
                        ("Content-Type", "text/plain; charset=utf-8"),
                        ("Content-Length", str(len(body))),
                    ],
                )
                return [body]
            return metrics_app(environ, start_response)

        server_class = _IPv6Server if ":" in config.host else WSGIServer
        self.server = make_server(
            config.host,
            config.port,
            app,
            server_class=server_class,
            handler_class=_QuietHandler,
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="metrics-http",
            daemon=True,
        )

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

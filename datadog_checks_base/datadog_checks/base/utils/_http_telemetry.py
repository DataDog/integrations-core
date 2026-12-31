# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from collections.abc import Callable
from contextlib import suppress
from typing import Literal
from weakref import finalize

from .http_exceptions import HTTPClientConnectionError, HTTPClientSSLError, HTTPClientTimeoutError

BackendPath = Literal['requests', 'httpx2', 'requests_fallback']
MetricFamily = Literal['attempts', 'requests', 'opt_ins']
RequestErrorOutcome = Literal['body_error', 'tls_error', 'timeout', 'connection_error', 'request_error']
Sink = Callable[[MetricFamily, str, str, str], None]


def request_error_outcome(error: Exception) -> RequestErrorOutcome:
    if isinstance(error, HTTPClientSSLError):
        return 'tls_error'
    if isinstance(error, HTTPClientTimeoutError):
        return 'timeout'
    if isinstance(error, HTTPClientConnectionError):
        return 'connection_error'
    return 'request_error'


class HTTPTelemetry:
    def __init__(self, sink: Sink, name: str, check_module: str) -> None:
        self._sink = sink
        # Do not use config-supplied aliases or custom-check names. Agent verifies the package against its own catalog.
        namespace, _, package = check_module.partition('.')
        package = package.partition('.')[0]
        self._integration = (
            package
            if namespace == 'datadog_checks'
            and package == name
            and len(package) <= 64
            and package.isascii()
            and package.isidentifier()
            and package == package.lower()
            else 'other'
        )

    def emit(self, family: MetricFamily, path: BackendPath | Literal[''], outcome: str) -> None:
        with suppress(Exception):
            self._sink(family, self._integration, path, outcome)


class HTTPAttempt:
    """Finish one backend attempt; only the serving backend finishes the logical request."""

    def __init__(self, telemetry: HTTPTelemetry, path: BackendPath) -> None:
        self._telemetry = telemetry
        self._path = path
        self._finished = False

    def start_fallback(self) -> 'HTTPAttempt':
        self.finish('connection_error', final=False)
        return HTTPAttempt(self._telemetry, 'requests_fallback')

    def watch_body(self, owner: object) -> None:
        finalizer = finalize(owner, self.finish, 'abandoned')
        finalizer.atexit = False

    def finish(self, outcome: str | int, *, final: bool = True) -> None:
        if self._finished:
            return
        self._finished = True
        if isinstance(outcome, int):
            outcome = f'{outcome // 100}xx' if 100 <= outcome < 600 else 'other_status'
        self._telemetry.emit('attempts', self._path, outcome)
        if final:
            self._telemetry.emit('requests', self._path, outcome)

# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


"""Remote query events."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import ValidationError

from .contract import (
    RemoteQueryEmit,
    RemoteQueryEvent,
    RemoteQueryExecuteRequest,
    RemoteQueryFailure,
    RemoteQueryRequest,
    RemoteQueryRunStats,
    RemoteQueryTunnelRequest,
    validation_message,
)

LOGGER = logging.getLogger(__name__)


def raise_if_timed_out(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise RemoteQueryFailure('timeout', 'Remote query exceeded timeoutMs.', retryable=True)


def remaining_wall_ms(deadline: float) -> int:
    """Clamp remaining database timeout to at least 1 ms: zero would disable server timeouts."""
    return max(1, int((deadline - time.monotonic()) * 1000))


def check_is_cancelled(check: Any) -> bool:
    """Whether the check reports itself cancelled, honoring both runtime shapes.

    The Agent runtime exposes `is_cancelled` as a plain bool attribute on the check
    object, while other runtimes (and test doubles) may expose a callable hook. An
    absent attribute carries no cancellation signal.
    """
    is_cancelled = getattr(check, 'is_cancelled', None)
    if is_cancelled is None:
        return False
    return bool(is_cancelled() if callable(is_cancelled) else is_cancelled)


def raise_if_cancelled(check: Any) -> None:
    if check_is_cancelled(check):
        raise RemoteQueryFailure('cancelled', 'Remote query run was cancelled.', retryable=True)


def started_metadata(request: RemoteQueryExecuteRequest) -> dict[str, Any]:
    return {
        'status': 'STARTED',
        'operation': request.operation,
        'includeSchema': request.include_schema,
        'resultDelivery': request.result_delivery.model_dump(by_alias=True),
    }


def succeeded_metadata() -> dict[str, Any]:
    return {'status': 'SUCCEEDED'}


def stats_metadata(stats: RemoteQueryRunStats, started_at: float) -> dict[str, Any]:
    return {
        'rowsEmitted': stats.rows_emitted,
        'pagesEmitted': stats.pages_emitted,
        'bytesEmitted': stats.bytes_emitted,
        'elapsedMs': elapsed_ms(started_at),
    }


def failed_event(
    code: str,
    message: str,
    retryable: bool = False,
    stats: Mapping[str, Any] | None = None,
    elapsed_ms: int | None = None,
) -> RemoteQueryEvent:
    metadata: dict[str, Any] = {
        'status': 'FAILED',
        'error': {'code': code, 'message': message, 'retryable': retryable},
    }
    if stats is not None:
        metadata['stats'] = dict(stats)
    elif elapsed_ms is not None:
        metadata['stats'] = {'elapsedMs': elapsed_ms}
    return RemoteQueryEvent('error', metadata)


def matched_resolve_event(
    host: str | None,
    port: int | None,
    configured_dbname: str | None,
    resolved_dbname: str,
    database_instance: str | None,
) -> RemoteQueryEvent:
    """The per-check MATCHED resolve verdict: sanitized effective identity, no payload."""
    match: dict[str, Any] = {}
    if host is not None:
        match['host'] = host
    if port is not None:
        match['port'] = port
    if configured_dbname is not None:
        match['configuredDbname'] = configured_dbname
    match['resolvedDbname'] = resolved_dbname
    if database_instance is not None:
        match['databaseInstance'] = database_instance
    return RemoteQueryEvent('final', {'status': 'MATCHED', 'match': match})


def emit_event(emit: RemoteQueryEmit, event: RemoteQueryEvent) -> None:
    emit(event.event_type, json.dumps(event.metadata, default=str), event.payload)


def elapsed_ms(started_at: float) -> int:
    return max(0, int((time.monotonic() - started_at) * 1000))


def parse_agent_rpc_request(
    request_json: str | bytes | bytearray,
) -> tuple[Mapping[str, Any] | None, float, RemoteQueryEvent | None]:
    """Parse the bridge's request JSON, starting the run clock at the same boundary.

    Returns the parsed request object, the monotonic run start captured before the parse,
    and a failure event when the request is not a usable JSON object — malformed JSON or
    a non-object value: exactly one of the request and the failure event is set. The run
    start is captured before the parse so the budgets and ordinary elapsed stats of even a
    malformed request begin at the same request boundary.
    """
    started_at = time.monotonic()
    try:
        request = json.loads(request_json)
    except (TypeError, ValueError):
        return (
            None,
            started_at,
            failed_event('invalid_request', 'Invalid remote query request: request_json must be a valid JSON object.'),
        )
    if not isinstance(request, Mapping):
        return (
            None,
            started_at,
            failed_event('invalid_request', 'Invalid remote query request: request_json must be a JSON object.'),
        )
    return request, started_at, None


def emit_agent_rpc_events(emit: RemoteQueryEmit, events: Iterator[RemoteQueryEvent]) -> None:
    """Pump one event iterator into the Agent's emit callback.

    A callback failure (or any exception the generator raises) first closes the generator
    so its own cleanup — page buffers, database resources — runs, then propagates.
    """
    try:
        for event in events:
            emit_event(emit, event)
    except BaseException:
        events.close()
        raise


def validate_request(request: Any) -> RemoteQueryExecuteRequest:
    """Validate a raw execute request as the Agent's Private Action Runner shape.

    A raw request always takes the strict `RemoteQueryRequest` path, whose delivery requires
    `runId`. The only request this accepts as is already is a `RemoteQueryTunnelRequest`: an
    instance only the tunnel wire adapter builds, from a request it has validated against the
    Magic Tunnel wire. No mapping can reach that branch.
    """
    if isinstance(request, RemoteQueryTunnelRequest):
        return request
    try:
        return RemoteQueryRequest.model_validate(request)
    except ValidationError as error:
        raise RemoteQueryFailure('invalid_request', validation_message(error)) from None


def sanitized_failure(error: Exception) -> RemoteQueryFailure:
    """The failure safe to report outside the Agent: the error itself, or a fixed `query_failed`."""
    if isinstance(error, RemoteQueryFailure):
        return error
    # Driver/transport exceptions can contain credentials, SQL or result values.
    LOGGER.error('Remote query execution failed')
    return RemoteQueryFailure('query_failed', 'Remote query execution failed.')


def query_failure_event(error: Exception, started_at: float, stats: RemoteQueryRunStats | None) -> RemoteQueryEvent:
    error = sanitized_failure(error)
    return failed_event(
        error.code,
        error.message,
        error.retryable,
        stats=stats_metadata(stats, started_at) if stats is not None else None,
        elapsed_ms=elapsed_ms(started_at),
    )

# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)


"""The Agent's Magic Tunnel wire for remote queries.

The Agent's tunnel path calls one synchronous Python method on the loaded check,
`remote_query(request_json) -> str`, and requires a single final JSON answer. This module
adapts that wire to the composed handlers of `datadog_checks.base.utils.remote_queries`
without relaxing their request validation:

- Request: the Agent's vocabulary is `resolve` and `execute`; the handlers' is
  `resolve_target` and `produce_json_pages`. A resolve carries the target alone and is
  handed to the handler as the strict `resolve_target` request. An execute is validated
  here against the exact tunnel shape and handed over as a `RemoteQueryTunnelRequest`, the
  Private Action Runner request minus the run ID, which the tunnel does not have. A raw
  request that reaches a handler is always validated as the Private Action Runner request,
  whose delivery requires `runId`.
- Identity: the upload ID identifies the intake upload session and is never used as a crawl
  or run ID. Intake stamps the session's own crawl ID into every page.
- Answer: exactly `{"status":"MATCHED"}` or `{"status":"SUCCEEDED"}`, or `{"status":"FAILED",
  "error":{"code","message"}}`; the Agent rejects any other field. Rows never cross this
  boundary, only the final outcome does.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from .contract import RemoteQueryEvent, RemoteQueryTunnelRequest, validation_message
from .events import elapsed_ms
from .handler import (
    REMOTE_QUERY_OPERATION_PRODUCE_JSON_PAGES,
    REMOTE_QUERY_OPERATION_RESOLVE_TARGET,
    RemoteQueryHandler,
)

LOGGER = logging.getLogger(__name__)

TUNNEL_OPERATION_RESOLVE = 'resolve'
TUNNEL_OPERATION_EXECUTE = 'execute'

# The one limit the delivery model defaults when absent. The Agent always injects it, and the
# tunnel must not silently run with the model's default wall instead of the worker's.
TUNNEL_TIMEOUT_LIMIT_KEY = 'timeoutMs'


@dataclass(frozen=True)
class TunnelCall:
    """One parsed tunnel request: the handler operation and the request it validates."""

    operation: str
    request: Mapping[str, Any] | RemoteQueryTunnelRequest
    started_at: float


class TunnelRequestError(Exception):
    """The tunnel request is unusable; the message is fixed text that never echoes the request."""


def answer(status: str) -> str:
    """The final answer for a non-failure outcome (`MATCHED` or `SUCCEEDED`)."""
    return json.dumps({'status': status}, separators=(',', ':'))


def failed_answer(code: str, message: str) -> str:
    """The final answer for a failure: the Agent accepts exactly a code and a message."""
    return json.dumps({'status': 'FAILED', 'error': {'code': code, 'message': message}}, separators=(',', ':'))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def parse_tunnel_request(request_json: str | bytes | bytearray) -> TunnelCall:
    """Parse and validate one tunnel request, starting the run clock at the same boundary.

    Raises `TunnelRequestError` with fixed text when the request is not a valid tunnel
    resolve or execute request: malformed JSON, duplicate keys, an unknown operation or
    field, a missing field, or a value the models reject.
    """
    started_at = time.monotonic()
    try:
        request = json.loads(request_json, object_pairs_hook=_unique_object)
    except (TypeError, ValueError, RecursionError):
        raise TunnelRequestError('Invalid remote query request: request must be a valid JSON object.') from None
    if not isinstance(request, dict):
        raise TunnelRequestError('Invalid remote query request: request must be a JSON object.')
    operation = request.get('operation')
    if operation == TUNNEL_OPERATION_RESOLVE:
        # Only the target belongs on a resolve; the strict resolve request rejects the rest.
        return TunnelCall(
            TUNNEL_OPERATION_RESOLVE,
            {**request, 'operation': REMOTE_QUERY_OPERATION_RESOLVE_TARGET},
            started_at,
        )
    if operation != TUNNEL_OPERATION_EXECUTE:
        raise TunnelRequestError('Invalid remote query request: unknown operation.')
    delivery = request.get('resultDelivery')
    limits = delivery.get('limits') if isinstance(delivery, dict) else None
    if isinstance(limits, dict) and TUNNEL_TIMEOUT_LIMIT_KEY not in limits:
        raise TunnelRequestError(
            'Invalid remote query request: resultDelivery.limits.{} is required.'.format(TUNNEL_TIMEOUT_LIMIT_KEY)
        )
    try:
        parsed = RemoteQueryTunnelRequest.model_validate(
            {**request, 'operation': REMOTE_QUERY_OPERATION_PRODUCE_JSON_PAGES}
        )
    except ValidationError as error:
        raise TunnelRequestError(validation_message(error)) from None
    return TunnelCall(TUNNEL_OPERATION_EXECUTE, parsed, started_at)


def answer_from_events(events: Iterator[RemoteQueryEvent], success_status: str) -> str:
    """Reduce a handler's event stream to the tunnel's single final answer.

    STARTED metadata is dropped; the first `error` event or the `final` event decides the
    answer. A stream that ends without either is an internal error rather than a success.
    The generator is always closed so the handler's cleanup runs.
    """
    try:
        for event in events:
            if event.event_type == 'error':
                error = event.metadata.get('error', {})
                return failed_answer(
                    str(error.get('code') or 'internal_error'),
                    str(error.get('message') or 'Remote query failed.'),
                )
            if event.event_type == 'final':
                if event.metadata.get('status') == success_status:
                    return answer(success_status)
                return failed_answer('internal_error', 'Remote query finished with an unexpected outcome.')
    finally:
        close = getattr(events, 'close', None)
        if close is not None:
            close()
    return failed_answer('internal_error', 'Remote query ended without an outcome.')


def run_tunnel_remote_query(handler: RemoteQueryHandler | None, request_json: str | bytes | bytearray) -> str:
    """Serve one tunnel request through the check's composed handler; always return an answer.

    Only a cancellation signal or interpreter exit propagates; every other failure becomes a
    fixed-text `FAILED` answer, so no driver or transport message can reach the Agent.
    """
    try:
        call = parse_tunnel_request(request_json)
    except TunnelRequestError as error:
        return failed_answer('invalid_request', str(error))
    if handler is None:
        return failed_answer('unsupported_operation', 'Check does not support remote queries.')
    try:
        if call.operation == TUNNEL_OPERATION_RESOLVE:
            return answer_from_events(handler.resolve(call.request), 'MATCHED')
        return answer_from_events(handler.execute(call.request, call.started_at), 'SUCCEEDED')
    except Exception:
        LOGGER.error('Remote query failed unexpectedly after %d ms', elapsed_ms(call.started_at))
        return failed_answer('internal_error', 'Remote query failed unexpectedly.')

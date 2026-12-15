# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from asyncio import sleep
from collections.abc import Callable
from email.utils import mktime_tz, parsedate_tz
from random import random
from time import time

import httpx2

from ddev.ai.agent.exceptions import AgentAPIError, AgentConnectionError, AgentRateLimitError, ModelAccessError
from ddev.ai.runtime.errors import RefreshFailureCause
from ddev.ai.runtime.gateway_auth import LOGIN_HELP, REPLACE_PAT_HELP, GatewayAuthError, gateway_refresh_error
from ddev.ai.runtime.tokens import TokenProducer

GATEWAY_BASE_URL = "https://ai-gateway.datadoghq.com/ai/v1"
GATEWAY_URL = httpx2.URL(GATEWAY_BASE_URL)
MAX_TRANSIENT_RETRIES = 2
MAX_RETRY_AFTER = 60.0
TOGO_ML_APP_ID = "togo"
PROVIDER_HEADER = "x-ai-gateway-provider"
ATTRIBUTION_HEADER = "ml-app-id"
ML_APP_TAG_HEADER = "x-dd-tag-ml_app"
CREDENTIAL_HEADERS = ("authorization", "x-api-key", "x-goog-api-key", "dd-api-key", "dd-application-key")


class GatewayTransport(httpx2.AsyncBaseTransport):
    """Attach the PAT only to the public Gateway HTTPS origin and reject redirects."""

    def __init__(
        self,
        tokens: TokenProducer,
        transport: httpx2.AsyncBaseTransport,
        *,
        provider: str,
        direct_auth_header: str = "authorization",
        token_for_probe: Callable[[], str | None] | None = None,
    ) -> None:
        self._tokens = tokens
        self._provider = provider
        self._transport = transport
        self._direct_auth_header = direct_auth_header
        self._token_for_probe = token_for_probe

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send the request without exposing the PAT or error response body to the SDK."""
        url = request.url
        if (url.scheme, url.host, url.port) != (GATEWAY_URL.scheme, GATEWAY_URL.host, GATEWAY_URL.port):
            raise GatewayAuthError("Refusing to send an AI Gateway request outside its HTTPS origin.")

        # The model ID already selects the provider. Sending both selectors breaks routing.
        for header in (*CREDENTIAL_HEADERS, self._direct_auth_header, PROVIDER_HEADER, "cookie", "proxy-authorization"):
            request.headers.pop(header, None)
        request.headers[ATTRIBUTION_HEADER] = TOGO_ML_APP_ID
        request.headers[ML_APP_TAG_HEADER] = TOGO_ML_APP_ID
        replayable = isinstance(request.stream, httpx2.ByteStream)
        probe_token = self._token_for_probe() if self._token_for_probe is not None else None
        # Keep retries here: the SDK treats even Gateway auth exceptions as retryable connection errors.
        max_retries = MAX_TRANSIENT_RETRIES if replayable and probe_token is None else 0
        retries_taken = 0
        refreshed = False
        while True:
            token = probe_token if probe_token is not None else await self._tokens.token_for(self._provider)
            try:
                response = await self._send(request, token)
            except AgentConnectionError:
                if retries_taken == max_retries:
                    raise
                delay = _retry_delay(retries_taken)
            else:
                status = response.status_code
                if status == 401 and probe_token is None and replayable and not refreshed:
                    self._tokens.reject(token)
                    await response.aclose()
                    refreshed = True
                    continue
                if (
                    retries_taken == max_retries
                    or not (status == 429 or 500 <= status < 600)
                    or response.headers.get("x-should-retry") == "false"
                ):
                    break
                delay = _retry_delay(retries_taken, response.headers)
                await response.aclose()
            await sleep(delay)
            retries_taken += 1

        if status == 401 and probe_token is not None:
            await response.aclose()
            raise ModelAccessError(401)
        if 200 <= status < 300:
            return response
        if status == 401:
            self._tokens.reject(token)
        # The SDK includes error bodies in exception messages and debug logs.
        await response.aclose()
        if status == 401:
            if replayable:
                raise gateway_refresh_error(RefreshFailureCause.REPLACEMENT_REJECTED)
            raise GatewayAuthError(f"AI Gateway denied access (HTTP 401). {REPLACE_PAT_HELP}")
        if status == 403:
            raise GatewayAuthError(
                f"AI Gateway denied access (HTTP 403). {LOGIN_HELP} Confirm the ai_gateway_usage permission."
            )
        if 300 <= status < 400:
            raise GatewayAuthError(f"AI Gateway returned a redirect (HTTP {status}); it was not followed.")
        if status == 429:
            raise AgentRateLimitError("AI Gateway rate limit exceeded (HTTP 429).")
        raise AgentAPIError(status, f"AI Gateway request failed (HTTP {status}).")

    async def _send(self, request: httpx2.Request, token: str) -> httpx2.Response:
        request.headers["Authorization"] = f"Bearer {token}"
        try:
            return await self._transport.handle_async_request(request)
        except httpx2.TransportError as error:
            raise AgentConnectionError(
                "AI Gateway connection failed.", timed_out=isinstance(error, httpx2.TimeoutException)
            ) from None
        finally:
            request.headers.pop("Authorization", None)


def _retry_delay(retries_taken: int, headers: httpx2.Headers | None = None) -> float:
    if headers is not None and (delay := _retry_after(headers)) > 0:
        return min(delay, MAX_RETRY_AFTER)
    return min(0.5 * 2**retries_taken, 8.0) * (1 - 0.25 * random())


def _retry_after(headers: httpx2.Headers) -> float:
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        if delay := _seconds(headers.get(name)):
            return delay * scale
    return _seconds(headers.get("retry-after"), date=True)


def _seconds(value: str | None, *, date: bool = False) -> float:
    """Parse a positive, finite delay, ignoring malformed and out-of-range values."""
    try:
        seconds = float(value or "")
    except ValueError:
        if not date or not (parsed := parsedate_tz(value or "")):
            return 0.0
        try:
            return mktime_tz(parsed) - time()
        except (OverflowError, ValueError):
            return 0.0
    return seconds if 0 < seconds < float("inf") else 0.0

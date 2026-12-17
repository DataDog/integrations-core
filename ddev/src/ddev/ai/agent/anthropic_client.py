# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import anthropic
import httpx2

from ddev.ai.model_catalog import ANTHROPIC, ANTHROPIC_MESSAGES, ResolvedModel
from ddev.ai.runtime.connections import DirectAuthScheme, RouteConnection

DIRECT_AUTH = DirectAuthScheme("Authorization", "Bearer ")
# Skip SDK credential discovery and satisfy header validation before the transport runs.
SDK_AUTH_DISABLED = "togo-transport-auth"


def messages_client(connection: RouteConnection) -> anthropic.AsyncAnthropic:
    """Build a Messages client whose transport owns authentication."""
    endpoint = connection.base_url(ANTHROPIC_MESSAGES)
    # The SDK appends /v1/messages itself.
    return anthropic.AsyncAnthropic(
        api_key=SDK_AUTH_DISABLED,
        base_url=None if endpoint is None else endpoint.removesuffix("/v1"),
        http_client=anthropic.DefaultAsyncHttpxClient(
            transport=connection.transport(ANTHROPIC, direct_auth=DIRECT_AUTH),
            follow_redirects=False,
            trust_env=False,
        ),
        max_retries=connection.max_retries,
    )


def messages_headers(client: anthropic.AsyncAnthropic, model: ResolvedModel) -> dict[str, str]:
    """Apply binding headers per request, preserving the client's other beta flags."""
    headers = httpx2.Headers(model.binding.headers)
    if "anthropic-beta" in headers:
        defaults = httpx2.Headers(
            {name: value for name, value in client.default_headers.items() if isinstance(value, str)}
        )
        flags = f"{defaults.get('anthropic-beta', '')},{headers['anthropic-beta']}".split(",")
        headers["anthropic-beta"] = ",".join(dict.fromkeys(flag.strip() for flag in flags if flag.strip()))
    return dict(headers)

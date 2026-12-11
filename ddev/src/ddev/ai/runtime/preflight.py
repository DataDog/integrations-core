# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial

from ddev.ai.agent.exceptions import AgentConnectionError, ModelAccessError
from ddev.ai.agent.provider import ModelAccessCheck
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import DirectConnection, GatewayConnection, RouteConnection
from ddev.ai.runtime.errors import CredentialRefreshError, RefreshFailureCause
from ddev.ai.runtime.gateway_auth import (
    DD_AUTH_INSTALL_HELP,
    LOGIN_HELP,
    REPLACE_PAT_HELP,
    GatewayAuthError,
    GatewayTokenProducer,
)
from ddev.ai.runtime.notices import RouteSelected
from ddev.ai.runtime.tokens import TokenProducer
from ddev.ai.tools.registry import ToolRegistry
from ddev.config.model import ConfigurationError


@dataclass(frozen=True)
class RunRoute:
    """Record the route requested in config and the route fixed at startup for the whole run.

    The routes differ only on fallback; the reason is shown in the run log and TUI.
    """

    requested: Route
    effective: Route
    fallback_reason: str | None = None

    def describe(self) -> str:
        """Summarize the route choice without including credentials."""
        description = f"Requested route: {self.requested}; effective route: {self.effective}."
        if self.fallback_reason:
            return f"{description} {self.fallback_reason} AI Gateway access was not checked."
        return description


class RunPreflight:
    """Prepare a run-wide connection without creating phases or touching run state."""

    def __init__(self, registry: AgentProviderRegistry, events: RunEvents) -> None:
        self._configured_registry = registry
        self._events = events
        self.registry: AgentProviderRegistry | None = None
        self._tokens: TokenProducer | None = None
        self._connection: RouteConnection | None = None
        self._gateway_tokens: GatewayTokenProducer | None = None
        self._gateway_connection: GatewayConnection | None = None

    async def prepare(self, agents: Mapping[str, AgentConfig], report_route: Callable[[RunRoute], None]) -> RunRoute:
        """Choose the startup route and validate all selected agents before probing."""
        requested = self._configured_registry.requested_route
        gateway_tokens = GatewayTokenProducer(self._events) if requested is Route.AI_GATEWAY else None
        reason = None
        if gateway_tokens is not None and not gateway_tokens.available:
            gateway_tokens = None
            reason = "dd-auth was not found on PATH."

        direct_tokens = None
        connection: RouteConnection
        if gateway_tokens is None:
            direct_tokens = self._configured_registry.direct_tokens_for_run()
            self._tokens = direct_tokens
            connection = DirectConnection(direct_tokens)
        else:
            self._tokens = self._gateway_tokens = gateway_tokens
            self._gateway_connection = GatewayConnection(gateway_tokens, token_for_probe=gateway_tokens.token_for_probe)
            connection = self._gateway_connection
        self._connection = connection
        registry = self.registry = self._configured_registry.for_run(connection)
        try:
            for name, config in agents.items():
                try:
                    ToolRegistry.validate_names(config.tools)
                    registry.validate_config(config)
                    if direct_tokens is not None and not direct_tokens.has_key(config.provider):
                        raise ValueError(f"No direct credential is configured for {config.provider}.")
                except ValueError as error:
                    raise ValueError(f"Agent {name!r} ({config.model!r}, {connection.route}): {error}") from None
        except (ConfigurationError, ValueError) as error:
            if reason is not None:
                raise GatewayAuthError(
                    f"Requested route: ai-gateway; no effective route. {reason} "
                    f"{DD_AUTH_INSTALL_HELP} Direct fallback unavailable: {error}"
                ) from None
            raise

        route = RunRoute(requested, connection.route, reason)
        report_route(route)
        await self._events.notify(RouteSelected(route))
        return route

    async def check_access(self, agent: AgentConfig) -> ModelAccessCheck:
        if self.registry is None:
            raise ValueError("Prepare a route before checking model access.")
        if self._gateway_tokens is None:
            return await self.registry.check_access(agent)
        return await gateway_startup_probe(self._gateway_tokens, partial(self.registry.check_access, agent))

    def finish_startup(self) -> None:
        if self._gateway_connection is not None:
            self._gateway_connection.finish_startup()

    async def close(self) -> None:
        tokens, self._tokens = self._tokens, None
        if tokens is not None:
            tokens.clear()
        registry, self.registry = self.registry, None
        connection, self._connection = self._connection, None
        self._gateway_tokens = self._gateway_connection = None
        try:
            if registry is not None:
                await registry.close()
        finally:
            if connection is not None:
                await connection.aclose()


async def gateway_startup_probe[T](tokens: GatewayTokenProducer, probe: Callable[[], Awaitable[T]]) -> T:
    """Acquire a Gateway credential and retry the bounded probe once on rejection."""
    try:
        token = await tokens.token_for("", startup=True)
        try:
            return await probe()
        except ModelAccessError as error:
            if error.status_code != 401:
                raise
        tokens.reject(token)
        await tokens.token_for("", startup=True)
        return await probe()
    except CredentialRefreshError as error:
        if error.cause is RefreshFailureCause.CREDENTIAL_UNCHANGED:
            # No phase has started; give startup retry guidance instead of interrupted-phase Resume steps.
            raise GatewayAuthError(f"AI Gateway startup check failed. {error.cause} {REPLACE_PAT_HELP}") from None
        raise
    except AgentConnectionError as error:
        if error.timed_out:
            raise GatewayAuthError(f"AI Gateway startup check timed out. Retry the run. {LOGIN_HELP}") from None
        raise AgentConnectionError(f"AI Gateway startup connection failed. Retry the run. {LOGIN_HELP}") from None
    except ModelAccessError as error:
        if error.status_code == 401:
            cause = RefreshFailureCause.REPLACEMENT_REJECTED
            raise GatewayAuthError(f"AI Gateway startup check failed. {cause} {REPLACE_PAT_HELP}") from None
        raise GatewayAuthError(f"AI Gateway startup check failed. Retry the run. {LOGIN_HELP}") from None
    except asyncio.CancelledError as error:
        error.add_note(f"AI Gateway startup cancelled. {LOGIN_HELP}")
        raise

# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
from collections.abc import Callable, Mapping, Set

from ddev.ai.agent.exceptions import AgentError
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import DirectConnection, GatewayConnection, RouteConnection, RunRoute
from ddev.ai.runtime.errors import CredentialRefreshError
from ddev.ai.runtime.gateway_auth import DD_AUTH_INSTALL_HELP, LOGIN_HELP, GatewayAuthError, GatewayTokenProducer
from ddev.ai.runtime.gateway_catalog import fetch_gateway_model_ids
from ddev.ai.runtime.notices import GatewayPreflightFinished, RouteSelected
from ddev.ai.runtime.tokens import TokenProducer
from ddev.ai.tools.registry import ToolRegistry
from ddev.config.model import ConfigurationError


class RunPreflight:
    """Prepare a run-wide connection without creating phases or touching run state."""

    def __init__(self, registry: AgentProviderRegistry, events: RunEvents) -> None:
        self._configured_registry = registry
        self._events = events
        self.registry: AgentProviderRegistry | None = None
        self._tokens: TokenProducer | None = None
        self._connection: RouteConnection | None = None

    async def prepare(
        self,
        agents: Mapping[str, AgentConfig],
        report_route: Callable[[RunRoute], None],
        *,
        pending_agents: Set[str],
        saved_route: RunRoute | None = None,
    ) -> tuple[RunRoute, GatewayPreflightFinished | None]:
        """Choose a route and validate all selected agents before any phases start."""
        requested = self._configured_registry.requested_route if saved_route is None else saved_route.requested
        effective = requested if saved_route is None else saved_route.effective
        gateway_tokens = GatewayTokenProducer(self._events) if effective is Route.AI_GATEWAY else None
        reason = None
        if gateway_tokens is not None and not gateway_tokens.available:
            reason = "dd-auth was not found on PATH."
            if saved_route is not None:
                raise GatewayAuthError(f"The saved route is AI Gateway. {reason} Install dd-auth to resume this run.")
            gateway_tokens = None

        direct_tokens = None
        gateway_connection = None
        if gateway_tokens is None:
            direct_tokens = self._configured_registry.direct_tokens_for_run()
            self._tokens = direct_tokens
            self._connection = DirectConnection(direct_tokens)
        else:
            self._tokens = gateway_tokens
            self._connection = gateway_connection = GatewayConnection(gateway_tokens)
        registry = self.registry = self._configured_registry.for_run(self._connection)
        gateway_bindings: dict[str, str] = {}
        try:
            for name, config in agents.items():
                try:
                    ToolRegistry.validate_names(config.tools)
                    registry.validate_config(config)
                    if direct_tokens is not None and not direct_tokens.has_key(config.provider):
                        raise ValueError(f"No direct credential is configured for {config.provider}.")
                    if gateway_connection is not None and name in pending_agents:
                        resolved = registry.model_resolver.resolve(
                            config.model, route=Route.AI_GATEWAY, provider=config.provider
                        )
                        gateway_bindings[name] = resolved.binding.model
                except ValueError as error:
                    raise ValueError(f"Agent {name!r} ({config.model!r}, {self._connection.route}): {error}") from None
        except (ConfigurationError, ValueError) as error:
            if reason is not None:
                raise GatewayAuthError(
                    f"Requested route: ai-gateway; no effective route. {reason} "
                    f"{DD_AUTH_INSTALL_HELP} Direct fallback unavailable: {error}"
                ) from None
            raise

        route = saved_route or RunRoute(requested, self._connection.route, reason)
        report_route(route)
        await self._events.notify(RouteSelected(route))
        if gateway_connection is None or gateway_tokens is None or not gateway_bindings:
            return route, None

        await gateway_tokens.token_for("", startup=True)
        try:
            advertised = await fetch_gateway_model_ids(gateway_connection)
        except CredentialRefreshError:
            raise
        except (AgentError, RunAbortError) as error:
            result = GatewayPreflightFinished(warning=str(error))
        except asyncio.CancelledError as error:
            error.add_note(f"AI Gateway catalog check cancelled. {LOGIN_HELP}")
            raise
        else:
            missing = [f"{name!r} ({model})" for name, model in gateway_bindings.items() if model not in advertised]
            if missing:
                names = ', '.join(missing)
                if saved_route is not None:
                    raise GatewayAuthError(f"The saved models are no longer available on AI Gateway: {names}.")
                raise GatewayAuthError(f"AI Gateway does not advertise the models selected for: {names}.")
            result = GatewayPreflightFinished()
        await self._events.notify(result)
        return route, result

    async def close(self) -> None:
        tokens, self._tokens = self._tokens, None
        if tokens is not None:
            tokens.clear()
        registry, self.registry = self.registry, None
        connection, self._connection = self._connection, None
        try:
            if registry is not None:
                await registry.close()
        finally:
            if connection is not None:
                await connection.aclose()

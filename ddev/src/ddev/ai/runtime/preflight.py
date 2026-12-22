# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import math
from collections.abc import Callable, Mapping, Set
from typing import Never

from ddev.ai.agent.exceptions import AgentError
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.run_events import Answered, NotAnswered, RunEvents
from ddev.ai.runtime.connections import DirectConnection, GatewayConnection, RouteConnection, RunRoute
from ddev.ai.runtime.errors import CredentialRefreshError
from ddev.ai.runtime.gateway_auth import LOGIN_HELP, GatewayTokenProducer
from ddev.ai.runtime.gateway_catalog import fetch_gateway_model_ids
from ddev.ai.runtime.notices import (
    DdAuthAction,
    DdAuthMissing,
    GatewayPreflightFinished,
    PreflightFailed,
    RouteSelected,
)
from ddev.ai.runtime.tokens import DirectTokenProducer, TokenProducer
from ddev.ai.tools.registry import ToolRegistry
from ddev.config.model import ConfigurationError

DD_AUTH_MISSING = "dd-auth was not found on PATH."
API_KEY_FALLBACK = f"{DD_AUTH_MISSING} The run uses your API key instead."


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
        fallback_reason = None
        if gateway_tokens is not None and not gateway_tokens.available:
            if saved_route is not None:
                await self._stop(
                    f"The saved route is AI Gateway. {DD_AUTH_MISSING} Install dd-auth to resume this run."
                )
            gateway_tokens = await self._route_without_dd_auth(agents)
            if gateway_tokens is None:
                fallback_reason = API_KEY_FALLBACK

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
        try:
            gateway_bindings = self._validate_agents(
                agents,
                registry,
                self._connection,
                direct_tokens=direct_tokens,
                pending_agents=pending_agents,
            )
        except (ConfigurationError, ValueError) as error:
            await self._stop(str(error))

        route = saved_route or RunRoute(requested, self._connection.route, fallback_reason)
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
                    await self._stop(f"The saved models are no longer available on AI Gateway: {names}.")
                await self._stop(f"AI Gateway does not advertise the models selected for: {names}.")
            result = GatewayPreflightFinished()
        await self._events.notify(result)
        return route, result

    async def _route_without_dd_auth(self, agents: Mapping[str, AgentConfig]) -> GatewayTokenProducer | None:
        """Ask what to do while AI Gateway is configured and its executable is missing.

        Return a producer once a retry finds the executable, or ``None`` to run on the
        configured API keys. An unanswered question ends the run, like Cancel.
        """
        unavailable = await self._direct_route_unavailable(agents)
        while True:
            match await self._events.ask(DdAuthMissing(unavailable), timeout=math.inf):
                case Answered(DdAuthAction.RETRY):
                    if (producer := GatewayTokenProducer(self._events)).available:
                        return producer
                case Answered(DdAuthAction.USE_API_KEY):
                    return None
                case Answered(DdAuthAction.CANCEL) | NotAnswered():
                    raise asyncio.CancelledError

    async def _direct_route_unavailable(self, agents: Mapping[str, AgentConfig]) -> str | None:
        """Why the configured keys cannot carry every selected model, or None when they can."""
        tokens = self._configured_registry.direct_tokens_for_run()
        connection = DirectConnection(tokens)
        registry = self._configured_registry.for_run(connection)
        try:
            self._validate_agents(agents, registry, connection, direct_tokens=tokens, pending_agents=set())
        except (ConfigurationError, ValueError) as error:
            return str(error)
        finally:
            await registry.close()
            await connection.aclose()
        return None

    @staticmethod
    def _validate_agents(
        agents: Mapping[str, AgentConfig],
        registry: AgentProviderRegistry,
        connection: RouteConnection,
        *,
        direct_tokens: DirectTokenProducer | None,
        pending_agents: Set[str],
    ) -> dict[str, str]:
        """Check every agent runs on the bound connection and return the Gateway wire models."""
        gateway_bindings: dict[str, str] = {}
        for name, config in agents.items():
            try:
                ToolRegistry.validate_names(config.tools)
                registry.validate_config(config)
                if direct_tokens is not None and not direct_tokens.has_key(config.provider):
                    raise ValueError(f"No direct credential is configured for {config.provider}.")
                if connection.route is Route.AI_GATEWAY and name in pending_agents:
                    resolved = registry.model_resolver.resolve(
                        config.model, route=Route.AI_GATEWAY, provider=config.provider
                    )
                    gateway_bindings[name] = resolved.binding.model
            except ValueError as error:
                raise ValueError(f"Agent {name!r} ({config.model!r}, {connection.route}): {error}") from None
        return gateway_bindings

    async def _stop(self, message: str) -> Never:
        """Report a preflight failure and stop the run before it writes state or starts phases."""
        await self._events.notify(PreflightFailed(message))
        raise RunAbortError(message)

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

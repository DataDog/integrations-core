# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

from collections.abc import Callable, Set
from functools import cached_property
from pathlib import Path

from ddev.ai.agent.build import AgentRuntimeFactory, AgentRuntimeFactoryProtocol
from ddev.ai.agent.exceptions import AgentError
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.errors import RunAbortError
from ddev.ai.phases.resources import ResourceUnavailableError
from ddev.ai.react.factory import ReActProcessFactory
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.connections import RunRoute
from ddev.ai.runtime.errors import CredentialRefreshError
from ddev.ai.runtime.model_selection import ModelSelection, RunModelSelection, SavedSelectionError
from ddev.ai.runtime.notices import GatewayPreflightFinished
from ddev.ai.runtime.preflight import RunPreflight
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.fs.file_registry import FileRegistry
from ddev.ai.tools.http.response_store import ResponseStore
from ddev.config.model import ConfigurationError


class RunResources:
    """Owns a run's model clients and credentials and supplies resources to its phases."""

    def __init__(
        self,
        provider_registry: AgentProviderRegistry,
        file_access_policy: FileAccessPolicy,
        agents: dict[str, AgentConfig],
        events: RunEvents,
        http_responses_dir: Path,
    ) -> None:
        self._configured_registry = provider_registry
        self._preflight = RunPreflight(provider_registry, events)
        self._file_access_policy = file_access_policy
        self._agents = agents
        self._events = events
        self._http_responses_dir = http_responses_dir

    @property
    def events(self) -> RunEvents:
        return self._events

    async def prepare(
        self,
        report_route: Callable[[RunRoute], None],
        *,
        pending_agents: Set[str] | None = None,
        saved: RunModelSelection | None = None,
    ) -> tuple[RunModelSelection, GatewayPreflightFinished | None]:
        try:
            route, preflight = await self._preflight.prepare(
                self._agents,
                report_route,
                pending_agents=self._agents.keys() if pending_agents is None else pending_agents,
                saved_route=saved.route if saved is not None else None,
            )
        except CredentialRefreshError:
            raise
        except (AgentError, RunAbortError, ValueError, ConfigurationError) as error:
            if saved is not None:
                raise SavedSelectionError(str(error)) from None
            raise
        saved_agents = saved.agents if saved is not None else {}
        resolver = self._configured_registry.model_resolver
        selections = {
            name: ModelSelection.capture(
                config.model,
                resolver.resolve(config.model, route=route.effective, provider=config.provider),
                max_tokens=config.max_tokens,
            )
            for name, config in self._agents.items()
            if name not in saved_agents
        }
        if saved is not None:
            if not selections:
                return saved, preflight
            return saved.model_copy(update={"agents": {**saved_agents, **selections}}), preflight
        return RunModelSelection(route=route, agents=selections), preflight

    async def close(self) -> None:
        await self._preflight.close()

    @cached_property
    def file_registry(self) -> FileRegistry:
        """Lazily-built, run-wide singleton FileRegistry."""
        return FileRegistry(policy=self._file_access_policy)

    def agent_config(self, name: str) -> AgentConfig:
        """Resolve a flow agent definition by name; typed error if absent."""
        try:
            return self._agents[name]
        except KeyError as e:
            raise ResourceUnavailableError(f"No agent definition named {name!r}. Known: {sorted(self._agents)}") from e

    @cached_property
    def response_store(self) -> ResponseStore:
        """HTTP response store shared by every agent of this launch or resume."""
        return ResponseStore(self._http_responses_dir)

    @cached_property
    def agent_runtime_factory(self) -> AgentRuntimeFactoryProtocol:
        """Ready-to-use generic runtime factory."""
        return AgentRuntimeFactory(
            provider_registry=self._preflight.registry or self._configured_registry,
            file_registry=self.file_registry,
            response_store=self.response_store,
        )

    @cached_property
    def process_factory(self) -> ReActProcessFactory:
        """Run-wide factory that creates scoped ReActProcesses."""
        return ReActProcessFactory(
            self.agent_runtime_factory.build_runtime,
            self._events,
            policy=self._file_access_policy,
        )

# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Final

from ddev.ai.agent.build import AgentRuntimeFactory, AgentRuntimeFactoryProtocol
from ddev.ai.agent.provider import ModelAccessCheck
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.model_catalog import Route
from ddev.ai.phases.resources import ResourceUnavailableError
from ddev.ai.react.factory import ReActProcessFactory
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.preflight import RunPreflight, RunRoute
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.fs.file_registry import FileRegistry
from ddev.ai.tools.http.response_store import ResponseStore

HTTP_RESPONSES_DIR_NAME: Final = "http_responses"


def new_execution_id() -> str:
    """A sortable, unique ID for one launch or resume of a run."""
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


class RunResources:
    """Owns a run's model clients and credentials and supplies resources to its phases."""

    def __init__(
        self,
        provider_registry: AgentProviderRegistry,
        file_access_policy: FileAccessPolicy,
        agents: dict[str, AgentConfig],
        events: RunEvents,
        run_root: Path,
    ) -> None:
        self._configured_registry = provider_registry
        self._preflight = RunPreflight(provider_registry, events)
        self._file_access_policy = file_access_policy
        self._agents = agents
        self._events = events
        self._run_root = run_root

    @property
    def events(self) -> RunEvents:
        return self._events

    async def prepare(
        self, report_route: Callable[[RunRoute], None], *, initial_agent: AgentConfig | None
    ) -> ModelAccessCheck | None:
        """Validate every model, then probe the first scheduled Gateway model."""
        route = await self._preflight.prepare(self._agents, report_route)
        check = None
        if route.effective is Route.AI_GATEWAY and initial_agent is not None:
            check = await self._preflight.check_access(initial_agent)
        self._preflight.finish_startup()
        return check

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
        """Run-wide HTTP response store."""
        # Each launch or resume writes to its own directory, so earlier executions' files are kept.
        return ResponseStore(self._run_root / HTTP_RESPONSES_DIR_NAME / new_execution_id())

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

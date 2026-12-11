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
from ddev.ai.agent.exceptions import AgentError
from ddev.ai.agent.provider import ModelAccessCheck
from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import AgentConfig
from ddev.ai.errors import RunAbortError
from ddev.ai.model_catalog import Route
from ddev.ai.phases.resources import ResourceUnavailableError
from ddev.ai.react.factory import ReActProcessFactory
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.manifest import ModelSelection, RunManifest, RunRoute, SavedSelectionError
from ddev.ai.runtime.preflight import RunPreflight
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.ai.tools.fs.file_registry import FileRegistry
from ddev.ai.tools.http.response_store import ResponseStore
from ddev.config.model import ConfigurationError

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
        self,
        report_route: Callable[[RunRoute], None],
        *,
        initial_agent: str | None,
        saved: RunManifest | None = None,
        resume: bool = False,
    ) -> tuple[RunManifest, list[ModelAccessCheck]]:
        """Bind agents once, probing all distinct bindings on resume or the first Gateway model on launch."""
        checks: list[ModelAccessCheck] = []
        try:
            route = await self._preflight.prepare(self._agents, report_route, saved=saved)
            manifest = saved if saved is not None else self._manifest(route)
            names = [initial_agent] if initial_agent is not None else []
            if resume:
                names.extend(name for name in manifest.agents if name != initial_agent)
            elif route.effective is Route.DIRECT:
                names.clear()
            checked: set[tuple[str, str, str, str, tuple[str, ...]]] = set()
            for name in names:
                selection = manifest.agents[name]
                key = (
                    selection.provider,
                    selection.protocol,
                    selection.canonical_model,
                    selection.wire_model,
                    selection.header_names,
                )
                if key in checked:
                    continue
                try:
                    checks.append(await self._preflight.check_access(self._preflight.agents[name]))
                except (AgentError, RunAbortError) as error:
                    if saved is not None:
                        raise SavedSelectionError(
                            f"{name} ({selection.wire_model}, {route.effective}): {error}"
                        ) from None
                    raise
                checked.add(key)
        except SavedSelectionError:
            raise
        except (AgentError, RunAbortError, ValueError, ConfigurationError) as error:
            if saved is not None:
                raise SavedSelectionError(str(error)) from None
            raise
        self._preflight.finish_startup()
        return manifest, checks

    def _manifest(self, route: RunRoute) -> RunManifest:
        selections: dict[str, ModelSelection] = {}
        for name, config in self._preflight.agents.items():
            if config.resolved_model is None or config.max_tokens is None:
                raise ValueError(f"Agent {name!r} has no prepared model selection.")
            selections[name] = ModelSelection.capture(
                config.resolved_model,
                requested=config.model,
                max_tokens=config.max_tokens,
                effort=config.reasoning_effort,
            )
        return RunManifest(
            version=1,
            route=route,
            catalog_revision=self._configured_registry.model_resolver.revision,
            agents=selections,
        )

    async def close(self) -> None:
        await self._preflight.close()

    @cached_property
    def file_registry(self) -> FileRegistry:
        """Lazily-built, run-wide singleton FileRegistry."""
        return FileRegistry(policy=self._file_access_policy)

    def agent_config(self, name: str) -> AgentConfig:
        """Resolve a flow agent definition by name; typed error if absent."""
        try:
            agents = self._preflight.agents if self._preflight.registry is not None else self._agents
            return agents[name]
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

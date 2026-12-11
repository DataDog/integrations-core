# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import ResolvedFlow, RuntimeVariables
from ddev.ai.phases.base import FlowContext
from ddev.ai.phases.messages import PhaseFailedMessage, PhaseTrigger
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import Answered, RunEvents
from ddev.ai.runtime.agent_log import AgentLogger
from ddev.ai.runtime.checkpoints import CheckpointManager, resolve_resume_state
from ddev.ai.runtime.errors import CredentialRefreshError
from ddev.ai.runtime.manifest import (
    LEGACY_RESUME_WARNING,
    LegacyResumeCancelled,
    LegacyResumeConfirmationRequired,
    RunManifest,
    RunRoute,
    SavedSelectionError,
)
from ddev.ai.runtime.notices import ConfirmLegacyResume, LegacyResumeAction, ModelsSelected, RunErrored, RunTimedOut
from ddev.ai.runtime.resources import RunResources
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.event_bus.exceptions import FatalProcessingError, OrchestratorHookError
from ddev.event_bus.orchestrator import BaseMessage, EventBusOrchestrator
from ddev.event_bus.shutdown import ShutdownKind, ShutdownRequest

DEFAULT_GRACE_PERIOD = 10.0
RUN_LOGGER = logging.getLogger(__name__)


class PhaseOrchestrator(EventBusOrchestrator):
    def __init__(
        self,
        resolved_flow: ResolvedFlow,
        phase_registry: PhaseRegistry,
        checkpoint_path: Path,
        runtime_variables: RuntimeVariables,
        provider_registry: AgentProviderRegistry,
        file_access_policy: FileAccessPolicy,
        resume: bool = False,
        grace_period: float = DEFAULT_GRACE_PERIOD,
        logger: logging.Logger | None = None,
        *,
        events: RunEvents,
        prepare_run_directory: Callable[[], None] | None = None,
    ) -> None:
        """Initialize the orchestrator.

        ``resolved_flow`` is a fully validated, reference-inlined flow obtained from
        ``engine.get_flow(name)``. ``phase_registry`` is the same registry the engine
        validated against, used to instantiate phase classes.

        ``provider_registry`` is the same configured registry used to validate agent
        definitions and constructs provider-specific agents on demand.

        ``file_access_policy`` bounds agent writes to its configured ``write_root``,
        which in production is the whole repository rather than a per-integration
        directory. Tools that need a narrower boundary (e.g. ``delete_file``) use
        ``file_access_policy``'s own deletion policy instead (see
        ``FileAccessPolicy.assert_deletable``).

        """
        max_timeout = runtime_variables.get("max_timeout")
        if max_timeout is not None and not isinstance(max_timeout, str):
            raise ValueError(f"'max_timeout' must be a scalar value, got {type(max_timeout).__name__}")
        super().__init__(
            logger=logger if logger is not None else RUN_LOGGER,
            grace_period=grace_period,
            max_timeout=float(max_timeout) if max_timeout is not None else None,
        )
        self._resolved_flow = resolved_flow
        self._phase_registry = phase_registry
        self._checkpoint_path = checkpoint_path
        self._runtime_variables = runtime_variables
        self._provider_registry = provider_registry
        self._file_access_policy = file_access_policy
        self._events = events
        self._resume = resume
        self._prepare_run_directory = prepare_run_directory
        self._resources: RunResources | None = None
        self._agent_logger: AgentLogger | None = None
        self._failed_phase: str | None = None
        self._failed_error: Exception | None = None

    @property
    def failed_phase(self) -> str | None:
        return self._failed_phase

    def _announce_route(self, route: RunRoute) -> None:
        if route.fallback_reason:
            self._logger.warning("%s", route.describe())
        else:
            self._logger.info("%s", route.describe())

    async def on_initialize(self) -> None:
        """Prepare credentials before touching run state or constructing phases."""
        checkpoint_manager = CheckpointManager(self._checkpoint_path)
        completed, frontier = (
            resolve_resume_state(self._resolved_flow, checkpoint_manager) if self._resume else (set(), set())
        )
        saved = RunManifest.read(checkpoint_manager.root) if self._resume else None
        if self._resume and saved is None:
            self._logger.warning("%s", LEGACY_RESUME_WARNING)
            match await self._events.ask(ConfirmLegacyResume(), timeout=300):
                case Answered(LegacyResumeAction.RESUME):
                    pass
                case Answered(LegacyResumeAction.CANCEL):
                    raise LegacyResumeCancelled("Resume cancelled. No run files were changed.")
                case _:
                    raise LegacyResumeConfirmationRequired(
                        f"{LEGACY_RESUME_WARNING} Open Togo in an interactive terminal to confirm Resume, "
                        "or choose Launch to start a new run."
                    )

        initial_agent = next(
            (
                agent
                for entry in self._resolved_flow.flow
                if entry.phase not in completed and (agent := self._resolved_flow.phases[entry.phase].agent) is not None
            ),
            None,
        )
        self._resources = RunResources(
            provider_registry=self._provider_registry,
            file_access_policy=self._file_access_policy,
            agents=self._resolved_flow.agents,
            events=self._events,
            run_root=checkpoint_manager.root,
        )
        try:
            manifest, checks = await self._resources.prepare(
                self._announce_route, initial_agent=initial_agent, saved=saved, resume=self._resume
            )
        except asyncio.CancelledError as error:
            for note in getattr(error, "__notes__", ()):
                self._logger.info("%s", note)
            raise
        for check in checks:
            self._logger.info(
                "Model startup check: HTTP %s for %s (response model matched: %s)%s",
                check.status,
                check.requested_model,
                check.model_confirmed,
                f". {check.identity.describe()}" if check.identity is not None else "",
            )
        if self._prepare_run_directory is not None:
            self._prepare_run_directory()
        if saved is None:
            manifest.write(checkpoint_manager.root)
        self._logger.info("Model catalog revision: %s", manifest.catalog_revision)
        for name, selection in manifest.agents.items():
            self._logger.info("Model selection: %s", selection.describe(name))
        await self._events.notify(ModelsSelected(manifest))
        phase_agents = {phase_id: phase.agent for phase_id, phase in self._resolved_flow.phases.items() if phase.agent}
        self._agent_logger = AgentLogger(checkpoint_manager.root, manifest=manifest, phase_agents=phase_agents)
        self._agent_logger.subscribe(self._events)

        dependency_map: dict[str, list[str]] = {entry.phase: entry.dependencies for entry in self._resolved_flow.flow}
        if self._resume:
            self._logger.info(
                "Resuming: %d phase(s) completed, re-running frontier %r", len(completed), sorted(frontier)
            )

        context = FlowContext(
            runtime_variables=self._runtime_variables,
            flow_variables=self._resolved_flow.variables,
            logger=self._logger,
            resume_frontier=frozenset(frontier),
        )

        for entry in self._resolved_flow.flow:
            if entry.phase in completed:
                self._logger.info("Resuming: skipping already-completed phase %r", entry.phase)
                continue
            phase_config = self._resolved_flow.phases[entry.phase]
            phase = self._phase_registry.get(phase_config.class_).build(
                phase_id=entry.phase,
                config=phase_config,
                deps=dependency_map[entry.phase],
                resources=self._resources,
                checkpoint_manager=checkpoint_manager,
                context=context,
            )
            self.register_processor(phase, [PhaseTrigger])

        self.submit_message(PhaseTrigger(id="start", phase_id=None))
        for entry in self._resolved_flow.flow:
            if entry.phase in completed:
                self.submit_message(PhaseTrigger(id=f"{entry.phase}_resumed", phase_id=entry.phase))

    async def on_message_received(self, message: BaseMessage) -> None:
        """Stop the entire pipeline immediately when any phase fails."""
        if isinstance(message, PhaseFailedMessage):
            self._failed_phase = message.phase_id
            self._failed_error = message.error
            await self._events.notify(RunErrored())
            self.request_shutdown(ShutdownRequest.failed(message.error))

    async def on_error(self, error: OrchestratorHookError) -> None:
        """Stop the run after an unexpected orchestrator failure."""
        if isinstance(
            error.original_exception,
            (CredentialRefreshError, LegacyResumeCancelled, LegacyResumeConfirmationRequired, SavedSelectionError),
        ):
            # Preserve typed startup errors for the TUI after cleanup.
            self.request_shutdown(ShutdownRequest.failed(error.original_exception))
            return
        raise FatalProcessingError(str(error)) from error.original_exception

    async def on_finalize(self, exception: Exception | None) -> None:
        try:
            if self._resources is not None:
                await self._resources.close()
        finally:
            if self._agent_logger is not None:
                self._agent_logger.close()
        shutdown = self.shutdown_request
        if shutdown is not None and shutdown.kind is ShutdownKind.TIMED_OUT and shutdown.error is not None:
            await self._events.notify(RunTimedOut(shutdown.error))
        if exception is not None and self._failed_phase is not None:
            self._logger.error(
                "Pipeline aborted: phase '%s' failed: %s",
                self._failed_phase,
                self._failed_error or "<unknown>",
            )

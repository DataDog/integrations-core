# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

import asyncio
import inspect
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.engine import ResumeConfiguration
from ddev.ai.config.models import ResolvedFlow, RuntimeVariables
from ddev.ai.phases.base import FlowContext
from ddev.ai.phases.messages import PhaseFailedMessage, PhaseTrigger
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.agent_log import AgentLogger
from ddev.ai.runtime.checkpoints import CheckpointManager, resolve_resume_state
from ddev.ai.runtime.connections import RunRoute
from ddev.ai.runtime.errors import CredentialRefreshError
from ddev.ai.runtime.model_selection import LEGACY_RESUME_WARNING, SavedSelectionError
from ddev.ai.runtime.notices import ModelSelectionWarning, ModelsSelected, RunErrored, RunTimedOut
from ddev.ai.runtime.resources import RunResources
from ddev.ai.runtime.run_paths import RunPaths, new_execution_id
from ddev.ai.tools.core.artifacts import ArtifactDirs
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.event_bus.exceptions import FatalProcessingError, OrchestratorHookError
from ddev.event_bus.orchestrator import BaseMessage, EventBusOrchestrator
from ddev.event_bus.shutdown import ShutdownKind, ShutdownRequest

DEFAULT_GRACE_PERIOD = 10.0
RUN_LOGGER = logging.getLogger(__name__)


class RunOutcomeStatus(StrEnum):
    """Terminal status of a completed orchestrator run."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class RunOutcome:
    """Terminal result of one orchestrator run, recorded after cleanup."""

    status: RunOutcomeStatus
    failed_phase: str | None = None
    error: Exception | None = None


class PhaseOrchestrator(EventBusOrchestrator):
    def __init__(
        self,
        resolved_flow: ResolvedFlow,
        phase_registry: PhaseRegistry,
        run_paths: RunPaths,
        runtime_variables: RuntimeVariables,
        provider_registry: AgentProviderRegistry,
        file_access_policy: FileAccessPolicy,
        resume: ResumeConfiguration | None = None,
        grace_period: float = DEFAULT_GRACE_PERIOD,
        logger: logging.Logger | None = None,
        *,
        events: RunEvents,
        run_parent: Path | None = None,
        before_open_run_dir: Callable[[], Awaitable[None] | None] | None = None,
    ) -> None:
        """Initialize the orchestrator.

        ``resolved_flow`` is a fully validated, reference-inlined flow obtained from
        ``engine.get_flow(name)``. ``phase_registry`` is the same registry the engine
        validated against, used to instantiate phase classes.

        `run_paths` names the files of the run directory. Each launch or resume is a new
        execution with its own directory for tool files, so they never mix with earlier ones.
        A fresh launch (no `resume`) empties the run directory once preflight succeeds, so a
        failed or cancelled start keeps the previous run.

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
        self._resolved_flow = resolved_flow if resume is None else resume.flow
        self._phase_registry = phase_registry
        self._run_paths = run_paths
        self._runtime_variables = runtime_variables
        self._provider_registry = provider_registry if resume is None else resume.registry
        self._file_access_policy = file_access_policy
        self._events = events
        self._resume = resume
        # Where the run directory's parent resolved when the run was set up; checked again before
        # a fresh launch empties the directory, so a symlink swapped in meanwhile is not followed.
        self._run_parent = run_parent if run_parent is not None else run_paths.root.parent.resolve()
        self._before_open_run_dir = before_open_run_dir
        self._resources: RunResources | None = None
        self._agent_logger: AgentLogger | None = None
        self._failed_phase: str | None = None
        self._failed_error: Exception | None = None
        self._completed_phases: set[str] = set()
        self._pending_cancellation: asyncio.CancelledError | None = None
        self._cancelled_during_finalize = False
        self._outcome: RunOutcome | None = None

    @property
    def failed_phase(self) -> str | None:
        return self._failed_phase

    @property
    def outcome(self) -> RunOutcome | None:
        """Terminal outcome recorded after cleanup, or `None` until finalized."""
        return self._outcome

    def _announce_route(self, route: RunRoute) -> None:
        if route.fallback_reason:
            self._logger.warning("%s", route.describe())
        else:
            self._logger.info("%s", route.describe())

    async def initialize(self) -> None:
        self._pending_cancellation = None
        try:
            await super().initialize()
        except asyncio.CancelledError as error:
            self._pending_cancellation = error
            raise

    async def process_messages(self) -> None:
        try:
            await super().process_messages()
        except asyncio.CancelledError as error:
            self._pending_cancellation = error
            raise

    async def on_initialize(self) -> None:
        """Prepare credentials before touching run state or constructing phases."""
        checkpoint_manager = CheckpointManager(self._run_paths)
        if self._resume is not None:
            self._validate_run_directory()
            completed, frontier = resolve_resume_state(self._resolved_flow, checkpoint_manager)
        else:
            completed, frontier = set(), set()
        self._completed_phases = set(completed)
        saved = self._resume.selection if self._resume is not None else None
        if self._resume is not None:
            warnings = self._resume.warnings if saved is not None else (LEGACY_RESUME_WARNING,)
            for warning in warnings:
                self._logger.warning("%s", warning)
            if saved is None:
                await self._events.notify(ModelSelectionWarning(LEGACY_RESUME_WARNING))

        artifacts = ArtifactDirs(
            run=self._run_paths.artifacts_dir,
            execution=self._run_paths.execution_dir(new_execution_id()),
        )
        self._resources = RunResources(
            provider_registry=self._provider_registry,
            file_access_policy=self._file_access_policy,
            agents=self._resolved_flow.agents,
            events=self._events,
            artifacts=artifacts,
        )
        pending_agents = (
            {
                agent
                for entry in self._resolved_flow.flow
                if entry.phase not in completed and (agent := self._resolved_flow.phases[entry.phase].agent) is not None
            }
            if self._resume
            else self._resolved_flow.agents.keys()
        )
        try:
            selection, preflight = await self._resources.prepare(
                self._announce_route, pending_agents=pending_agents, saved=saved
            )
        except asyncio.CancelledError as error:
            for note in getattr(error, "__notes__", ()):
                self._logger.info("%s", note)
            raise
        if preflight is not None:
            log = self._logger.warning if preflight.warning else self._logger.info
            log("%s", preflight.describe())
        if self._before_open_run_dir is not None:
            check = self._before_open_run_dir()
            if inspect.isawaitable(check):
                await check
        self._open_run_directory()
        if selection is not saved:
            selection.write(self._run_paths.model_selection_file)
        for name, model in selection.agents.items():
            self._logger.info("Model selection: %s", model.describe(name))
        if saved is not None and saved.agents:
            saved_models = tuple(dict.fromkeys(model.canonical for model in saved.agents.values()))
            await self._events.notify(ModelsSelected(saved_models))
        phase_agents = {phase_id: phase.agent for phase_id, phase in self._resolved_flow.phases.items() if phase.agent}
        self._agent_logger = AgentLogger(self._run_paths.agent_logs_dir, selection=selection, phase_agents=phase_agents)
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

    def _validate_run_directory(self) -> None:
        """Verify the run directory stays inside its validated parent and checkout."""
        root = self._run_paths.root
        parent = root.parent.resolve()
        if parent != self._run_parent:
            raise ValueError(f"Refusing to use run directory {root}: its location changed since the run started")
        if not parent.is_relative_to(self._file_access_policy.write_root):
            raise ValueError(f"Refusing to use run directory outside repository: {root}")
        if self._resume is not None and root.resolve() != parent / root.name:
            raise ValueError(f"Refusing to resume from redirected flow directory: {root}")

    def _open_run_directory(self) -> None:
        """Create the run directory, emptying it first on a fresh launch."""
        self._validate_run_directory()
        root = self._run_paths.root
        if self._resume is None:
            if root.is_symlink():
                root.unlink()
            elif root.exists():
                shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)

    async def on_message_received(self, message: BaseMessage) -> None:
        """Track completed phases and stop the pipeline immediately when any phase fails."""
        if isinstance(message, PhaseTrigger) and message.phase_id is not None:
            self._completed_phases.add(message.phase_id)
        elif isinstance(message, PhaseFailedMessage):
            self._failed_phase = message.phase_id
            self._failed_error = message.error
            await self._events.notify(RunErrored())
            self.request_shutdown(ShutdownRequest.failed(message.error))

    async def on_error(self, error: OrchestratorHookError) -> None:
        """Stop the run after an unexpected orchestrator failure."""
        if isinstance(error.original_exception, (CredentialRefreshError, SavedSelectionError)):
            # Preserve typed startup errors for the TUI after cleanup.
            self.request_shutdown(ShutdownRequest.failed(error.original_exception))
            return
        raise FatalProcessingError(str(error)) from error.original_exception

    def _resolve_outcome(
        self,
        exception: Exception | None,
        *,
        cleanup_error: Exception | None = None,
        cancelled: bool = False,
    ) -> RunOutcome:
        shutdown = self.shutdown_request
        if shutdown is not None and shutdown.kind is ShutdownKind.FAILED:
            return RunOutcome(
                status=RunOutcomeStatus.FAILED,
                failed_phase=self._failed_phase,
                error=shutdown.error or self._failed_error or exception,
            )
        if exception is not None:
            return RunOutcome(
                status=RunOutcomeStatus.FAILED,
                failed_phase=self._failed_phase,
                error=exception,
            )
        if cleanup_error is not None:
            return RunOutcome(
                status=RunOutcomeStatus.FAILED,
                failed_phase=self._failed_phase,
                error=cleanup_error,
            )
        if self._failed_phase is not None:
            return RunOutcome(
                status=RunOutcomeStatus.FAILED,
                failed_phase=self._failed_phase,
                error=self._failed_error,
            )
        if shutdown is not None and shutdown.kind is ShutdownKind.TIMED_OUT:
            return RunOutcome(status=RunOutcomeStatus.TIMED_OUT, error=shutdown.error)
        if cancelled or (shutdown is not None and shutdown.kind is ShutdownKind.CANCELLED):
            return RunOutcome(status=RunOutcomeStatus.CANCELLED)
        incomplete = [entry.phase for entry in self._resolved_flow.flow if entry.phase not in self._completed_phases]
        if incomplete:
            return RunOutcome(
                status=RunOutcomeStatus.FAILED,
                error=RuntimeError(f"Run ended before all phases completed: {', '.join(incomplete)}"),
            )
        return RunOutcome(status=RunOutcomeStatus.SUCCEEDED)

    async def finalize(self, exception: Exception | None) -> None:
        """Finish draining the executor and run cleanup once even if cancelled while finalizing."""
        self._cancelled_during_finalize = False
        finalize_task = asyncio.create_task(super().finalize(exception))
        cancelled_error: asyncio.CancelledError | None = None
        try:
            try:
                while not finalize_task.done():
                    try:
                        await asyncio.shield(finalize_task)
                    except asyncio.CancelledError as error:
                        if finalize_task.cancelled():
                            raise
                        cancelled_error = error
                        self._cancelled_during_finalize = True
                        if finalize_task.done():
                            break
                await finalize_task
            except Exception as error:
                effective_cancel = cancelled_error or self._pending_cancellation
                if effective_cancel is not None:
                    raise effective_cancel from error
                raise
        finally:
            self._pending_cancellation = None
        if cancelled_error is not None:
            if self._outcome is None or self._outcome.status is RunOutcomeStatus.SUCCEEDED:
                self._outcome = RunOutcome(status=RunOutcomeStatus.CANCELLED)
            raise cancelled_error
        shutdown = self.shutdown_request
        if shutdown is not None and shutdown.kind is ShutdownKind.TIMED_OUT and shutdown.error is not None:
            await self._events.notify(RunTimedOut(shutdown.error))

    async def on_finalize(self, exception: Exception | None) -> None:
        cleanup_error: Exception | None = None
        cancelled_in_cleanup = False
        try:
            try:
                if self._resources is not None:
                    await self._resources.close()
            except asyncio.CancelledError:
                cancelled_in_cleanup = True
                raise
            except Exception as error:
                cleanup_error = error
                raise
            finally:
                if self._agent_logger is not None:
                    try:
                        self._agent_logger.close()
                    except Exception as error:
                        if cleanup_error is None:
                            cleanup_error = error
                            raise
                        cleanup_error.add_note(f"Additional cleanup failure: {error!r}")
                        self._logger.error("Failed to close agent logger during cleanup: %s", error, exc_info=error)
            if exception is not None and self._failed_phase is not None:
                self._logger.error(
                    "Pipeline aborted: phase '%s' failed: %s",
                    self._failed_phase,
                    self._failed_error or "<unknown>",
                )
        finally:
            self._outcome = self._resolve_outcome(
                exception,
                cleanup_error=cleanup_error,
                cancelled=cancelled_in_cleanup or self._cancelled_during_finalize,
            )

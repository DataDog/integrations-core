# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Shared flow launch preparation, authorization, checkout locking, and execution helpers."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import ResolvedFlow, RuntimeVariables
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.orchestrator import RunOutcome, RunOutcomeStatus
from ddev.ai.runtime.run_paths import RunPaths
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.cli.meta.ai.checkout import (
    CHECKOUT_LOCK_FILENAME,
    LaunchRefusalReason,
    LaunchRefusedError,
    checkout_lock,
    fingerprint_run_dir,
    run_cancellable_scan,
    validate_target_paths,
)
from ddev.cli.meta.ai.runs import (
    RunTargetState,
    ai_runs_dir,
    has_resumable_run,
    inspect_run_dir_state,
    is_run_dir_nonempty,
)

if TYPE_CHECKING:
    from ddev.ai.config.engine import ResumeConfiguration
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator

__all__ = [
    "CHECKOUT_LOCK_FILENAME",
    "DEFAULT_LAUNCH_INTENT",
    "LaunchIntent",
    "LaunchMode",
    "LaunchRefusalReason",
    "LaunchRefusedError",
    "OrchestratorBuilder",
    "OrchestratorLike",
    "PreparedFlowLaunch",
    "ResumeResolver",
    "RunObserver",
    "RunTargetSnapshot",
    "RunTargetState",
    "build_orchestrator",
    "checkout_lock",
    "inspect_run_target",
    "inspect_run_target_async",
    "prepare_flow_launch",
    "run_flow",
    "run_orchestrator",
]


class OrchestratorLike(Protocol):
    """Object that can be run by the shared launch helper or TUI shell."""

    @property
    def failed_phase(self) -> str | None: ...

    async def run_async(self) -> None: ...


type OrchestratorBuilder = Callable[[RunEvents], OrchestratorLike]
type ResumeResolver = Callable[[str, Path], ResumeConfiguration]
type RunObserver = Callable[[RunEvents], None]


class LaunchMode(StrEnum):
    """Caller intent for the target run directory."""

    FRESH_ONLY = "fresh_only"
    REPLACE = "replace"
    RESUME = "resume"


@dataclass(frozen=True)
class RunTargetSnapshot:
    """Validated state and content fingerprint of a reviewed run directory."""

    run_dir: Path
    state: RunTargetState
    fingerprint: str

    @property
    def is_occupied(self) -> bool:
        """Return whether the target contains existing state that would be erased by a fresh run."""
        return self.state not in (RunTargetState.ABSENT, RunTargetState.EMPTY)


@dataclass(frozen=True)
class LaunchIntent:
    """Single launch-intent contract at the shared launch boundary."""

    mode: LaunchMode = LaunchMode.FRESH_ONLY
    replacement_snapshot: RunTargetSnapshot | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mode, LaunchMode):
            raise ValueError(f"Unsupported launch mode: {self.mode!r}.")
        if self.mode is LaunchMode.REPLACE and self.replacement_snapshot is None:
            raise ValueError("Replacing an existing run requires a reviewed replacement_snapshot.")
        if self.mode is not LaunchMode.REPLACE and self.replacement_snapshot is not None:
            raise ValueError(f"replacement_snapshot is only valid for mode='replace', got mode={self.mode.value!r}.")

    @classmethod
    def fresh_only(cls) -> LaunchIntent:
        return cls(LaunchMode.FRESH_ONLY)

    @classmethod
    def replace(cls, snapshot: RunTargetSnapshot) -> LaunchIntent:
        return cls(LaunchMode.REPLACE, snapshot)

    @classmethod
    def resume(cls) -> LaunchIntent:
        return cls(LaunchMode.RESUME)


DEFAULT_LAUNCH_INTENT = LaunchIntent()


@dataclass(frozen=True)
class PreparedFlowLaunch:
    """Validated dependencies and launch intent for constructing one `PhaseOrchestrator`."""

    flow: ResolvedFlow
    runtime_variables: RuntimeVariables
    write_root: Path
    run_paths: RunPaths
    run_parent: Path
    file_access_policy: FileAccessPolicy
    phase_registry: PhaseRegistry
    provider_registry: AgentProviderRegistry
    resume: ResumeConfiguration | None = None
    intent: LaunchIntent = DEFAULT_LAUNCH_INTENT

    def __post_init__(self) -> None:
        if not isinstance(self.intent, LaunchIntent):
            raise ValueError(f"Invalid launch intent: {self.intent!r}.")
        if self.intent.mode is LaunchMode.RESUME and self.resume is None:
            raise ValueError("Refusing to resume without a resolved ResumeConfiguration.")
        if self.intent.mode is not LaunchMode.RESUME and self.resume is not None:
            raise ValueError(
                f"resume configuration is only valid for mode='resume', got mode={self.intent.mode.value!r}."
            )
        if self.resume is not None and self.resume.flow.name != self.flow.name:
            raise ValueError(
                f"ResumeConfiguration flow {self.resume.flow.name!r} does not match launch flow {self.flow.name!r}."
            )


def inspect_run_target(
    flow: ResolvedFlow,
    *,
    repo_root: str | Path,
    cancel_event: threading.Event | None = None,
) -> RunTargetSnapshot:
    """Validate path safety, classify the run directory, and snapshot its current state."""
    _write_root, _run_parent, run_dir = validate_target_paths(repo_root, flow)
    try:
        state, _completed = inspect_run_dir_state(flow, run_dir)
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error
    return RunTargetSnapshot(
        run_dir=run_dir,
        state=state,
        fingerprint=fingerprint_run_dir(run_dir, state, cancel_event=cancel_event),
    )


async def inspect_run_target_async(flow: ResolvedFlow, *, repo_root: str | Path) -> RunTargetSnapshot:
    """Inspect and fingerprint a run target off the event loop with cooperative cancellation."""
    return await run_cancellable_scan(
        lambda cancel_event: inspect_run_target(flow, repo_root=repo_root, cancel_event=cancel_event)
    )


def _authorize_launch(
    prepared: PreparedFlowLaunch,
    *,
    cancel_event: threading.Event | None = None,
) -> None:
    """Verify path safety and launch-intent authorization against the live target directory."""
    _write_root, run_parent, run_dir = validate_target_paths(prepared.write_root, prepared.flow)
    if run_parent != prepared.run_parent or run_dir != prepared.run_paths.root:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use run directory {prepared.run_paths.root}: its location changed since preparation.",
            run_dir=prepared.run_paths.root,
        )

    match prepared.intent.mode:
        case LaunchMode.FRESH_ONLY:
            try:
                occupied = is_run_dir_nonempty(run_dir)
            except OSError as error:
                raise LaunchRefusedError(
                    LaunchRefusalReason.UNSAFE_TARGET,
                    f"Cannot safely inspect run directory {run_dir}: {error}",
                    run_dir=run_dir,
                ) from error
            if occupied:
                raise LaunchRefusedError(
                    LaunchRefusalReason.RUN_EXISTS,
                    f"Refusing to overwrite existing run state in {run_dir}.",
                    run_dir=run_dir,
                )
        case LaunchMode.REPLACE:
            current = inspect_run_target(prepared.flow, repo_root=prepared.write_root, cancel_event=cancel_event)
            if current != prepared.intent.replacement_snapshot:
                raise LaunchRefusedError(
                    LaunchRefusalReason.STALE_REPLACEMENT,
                    f"Refusing to replace run directory {current.run_dir}: target state changed after review.",
                    run_dir=current.run_dir,
                )
        case LaunchMode.RESUME:
            if prepared.resume is None:
                raise ValueError("Refusing to resume without a resolved ResumeConfiguration.")
            if not has_resumable_run(prepared.resume.flow, run_parent):
                raise LaunchRefusedError(
                    LaunchRefusalReason.NOT_RESUMABLE,
                    f"Refusing to resume {run_dir}: no resumable incomplete run state exists.",
                    run_dir=run_dir,
                )
        case _:
            raise ValueError(f"Unsupported launch mode: {prepared.intent.mode!r}.")


async def _authorize_launch_async(prepared: PreparedFlowLaunch) -> None:
    """Authorize a launch, offloading expensive replacement content scans off the event loop."""
    if prepared.intent.mode is LaunchMode.REPLACE:
        await run_cancellable_scan(lambda cancel_event: _authorize_launch(prepared, cancel_event=cancel_event))
    else:
        _authorize_launch(prepared)


def prepare_flow_launch(
    flow: ResolvedFlow,
    *,
    repo_root: str | Path,
    phase_registry: PhaseRegistry,
    provider_registry: AgentProviderRegistry,
    runtime_variables: RuntimeVariables | None = None,
    intent: LaunchIntent = DEFAULT_LAUNCH_INTENT,
    resume_config: ResumeConfiguration | None = None,
    resolve_resume: ResumeResolver | None = None,
) -> PreparedFlowLaunch:
    """Validate checkout containment and assemble dependencies for one flow launch."""
    if not isinstance(intent, LaunchIntent):
        raise ValueError(f"Invalid launch intent: {intent!r}.")
    write_root, run_parent, run_dir = validate_target_paths(repo_root, flow)

    variables: RuntimeVariables = dict(runtime_variables) if runtime_variables is not None else {}
    integration = variables.get("integration")
    if not isinstance(integration, str):
        raise ValueError(f"Flow {flow.name!r} must declare a required 'integration' input; got {integration!r}")

    is_resume = intent.mode is LaunchMode.RESUME
    resolved_resume = resume_config if is_resume else None
    if is_resume and resolved_resume is None:
        if resolve_resume is None:
            raise ValueError("Resuming a flow requires either resume_config or resolve_resume.")
        resolved_resume = resolve_resume(flow.name, ai_runs_dir(write_root))

    return PreparedFlowLaunch(
        flow=flow,
        runtime_variables=variables,
        write_root=write_root,
        run_paths=RunPaths(run_dir),
        run_parent=run_parent,
        file_access_policy=FileAccessPolicy(write_root=write_root, integration_name=integration),
        phase_registry=phase_registry,
        provider_registry=provider_registry,
        resume=resolved_resume,
        intent=intent,
    )


def build_orchestrator(
    prepared: PreparedFlowLaunch,
    events: RunEvents,
    *,
    grace_period: float | None = None,
    before_open_run_dir: Callable[[], Awaitable[None] | None] | None = None,
) -> PhaseOrchestrator:
    """Construct the single `PhaseOrchestrator` for a prepared launch."""
    from ddev.ai.runtime.orchestrator import DEFAULT_GRACE_PERIOD, PhaseOrchestrator

    return PhaseOrchestrator(
        resolved_flow=prepared.flow,
        phase_registry=prepared.phase_registry,
        run_paths=prepared.run_paths,
        runtime_variables=prepared.runtime_variables,
        provider_registry=prepared.provider_registry,
        file_access_policy=prepared.file_access_policy,
        events=events,
        resume=prepared.resume,
        grace_period=DEFAULT_GRACE_PERIOD if grace_period is None else grace_period,
        run_parent=prepared.run_parent,
        before_open_run_dir=before_open_run_dir,
    )


def _extract_launch_refusal(error: BaseException | None) -> LaunchRefusedError | None:
    seen: set[int] = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, LaunchRefusedError):
            return current
        current = current.__cause__
    return None


def _outcome_from_completion(orchestrator: OrchestratorLike | None) -> RunOutcome:
    recorded = getattr(orchestrator, "outcome", None)
    if isinstance(recorded, RunOutcome):
        return recorded
    failed_phase = getattr(orchestrator, "failed_phase", None)
    if isinstance(failed_phase, str):
        return RunOutcome(status=RunOutcomeStatus.FAILED, failed_phase=failed_phase)
    return RunOutcome(status=RunOutcomeStatus.SUCCEEDED)


def _outcome_from_failure(orchestrator: OrchestratorLike | None, error: Exception) -> RunOutcome:
    recorded = getattr(orchestrator, "outcome", None)
    if isinstance(recorded, RunOutcome) and recorded.status is RunOutcomeStatus.FAILED:
        return recorded
    failed_phase = getattr(orchestrator, "failed_phase", None)
    return RunOutcome(
        status=RunOutcomeStatus.FAILED,
        failed_phase=failed_phase if isinstance(failed_phase, str) else None,
        error=error,
    )


async def run_orchestrator(
    build: OrchestratorBuilder,
    *,
    observe: RunObserver | None = None,
) -> RunOutcome:
    """Run one orchestrator with a run-owned notice task group and return its outcome.

    Observers are registered on `RunEvents` before `build` or preflight runs.
    Notice tasks scheduled on the run's task group are drained before returning.
    Task cancellation (`asyncio.CancelledError`) is propagated after cleanup.
    """
    from ddev.ai.runtime.orchestrator import RUN_LOGGER

    orchestrator: OrchestratorLike | None = None
    try:
        async with asyncio.TaskGroup() as notice_task_group:
            events = RunEvents(logger=RUN_LOGGER, notice_task_group=notice_task_group)
            if observe is not None:
                observe(events)
            orchestrator = build(events)
            await orchestrator.run_async()
    except Exception as error:
        if isinstance(error, ExceptionGroup) and len(error.exceptions) == 1:
            error = error.exceptions[0]
        return _outcome_from_failure(orchestrator, error)

    return _outcome_from_completion(orchestrator)


async def run_flow(
    prepared: PreparedFlowLaunch,
    *,
    observe: RunObserver | None = None,
    grace_period: float | None = None,
) -> RunOutcome:
    """Authorize and execute a prepared flow under exclusive checkout ownership."""
    with checkout_lock(prepared.write_root):
        await _authorize_launch_async(prepared)
        outcome = await run_orchestrator(
            lambda events: build_orchestrator(
                prepared,
                events,
                grace_period=grace_period,
                before_open_run_dir=lambda: _authorize_launch_async(prepared),
            ),
            observe=observe,
        )

    if outcome.status is RunOutcomeStatus.FAILED:
        refusal = _extract_launch_refusal(outcome.error)
        if refusal is not None:
            raise refusal
    return outcome

# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Shared flow launch preparation and execution helpers, independent of Textual."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.models import ResolvedFlow, RuntimeVariables
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.orchestrator import RunOutcome, RunOutcomeStatus
from ddev.ai.runtime.run_paths import RunPaths
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.cli.meta.ai.runs import ai_runs_dir, flow_slug

if TYPE_CHECKING:
    from ddev.ai.config.engine import ResumeConfiguration
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator


class OrchestratorLike(Protocol):
    """Object that can be run by the shared launch helper or TUI shell."""

    @property
    def failed_phase(self) -> str | None: ...

    async def run_async(self) -> None: ...


type OrchestratorBuilder = Callable[[RunEvents], OrchestratorLike]
type ResumeResolver = Callable[[str, Path], ResumeConfiguration]
type RunObserver = Callable[[RunEvents], None]


@dataclass(frozen=True)
class PreparedFlowLaunch:
    """Validated dependencies for constructing one `PhaseOrchestrator`."""

    flow: ResolvedFlow
    runtime_variables: RuntimeVariables
    write_root: Path
    run_paths: RunPaths
    run_parent: Path
    file_access_policy: FileAccessPolicy
    phase_registry: PhaseRegistry
    provider_registry: AgentProviderRegistry
    resume: ResumeConfiguration | None = None


def prepare_flow_launch(
    flow: ResolvedFlow,
    *,
    repo_root: str | Path,
    phase_registry: PhaseRegistry,
    provider_registry: AgentProviderRegistry,
    runtime_variables: RuntimeVariables | None = None,
    resume: bool = False,
    resume_config: ResumeConfiguration | None = None,
    resolve_resume: ResumeResolver | None = None,
) -> PreparedFlowLaunch:
    """Validate checkout containment and assemble dependencies for one flow launch."""
    supplied_root = Path(repo_root)
    try:
        is_directory = supplied_root.is_dir()
    except OSError as error:
        raise ValueError(f"Checkout directory does not exist or is invalid: {repo_root}") from error
    if not is_directory:
        raise ValueError(f"Checkout directory does not exist or is not a directory: {repo_root}")
    try:
        write_root = supplied_root.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"Checkout directory does not exist or is invalid: {repo_root}") from error
    run_root = ai_runs_dir(write_root)
    run_parent = run_root.resolve()
    if not run_parent.is_relative_to(write_root):
        raise ValueError(f"Refusing to use AI run directory outside repository: {run_root}")
    run_dir = run_root / flow_slug(flow)
    if resume and not run_dir.resolve().is_relative_to(run_parent):
        raise ValueError(f"Refusing to resume from outside the AI run directory: {run_dir}")

    variables: RuntimeVariables = dict(runtime_variables) if runtime_variables is not None else {}
    integration = variables.get("integration")
    if not isinstance(integration, str):
        raise ValueError(f"Flow {flow.name!r} must declare a required 'integration' input; got {integration!r}")

    resolved_resume = resume_config if resume else None
    if resume and resolved_resume is None:
        if resolve_resume is None:
            raise ValueError("Resuming a flow requires either resume_config or resolve_resume.")
        resolved_resume = resolve_resume(flow.name, run_root)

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
    )


def build_orchestrator(
    prepared: PreparedFlowLaunch,
    events: RunEvents,
    *,
    grace_period: float | None = None,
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
    )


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
    """Execute a prepared flow through `PhaseOrchestrator` and return its terminal outcome."""
    return await run_orchestrator(
        lambda events: build_orchestrator(prepared, events, grace_period=grace_period),
        observe=observe,
    )

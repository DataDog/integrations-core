# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Shared flow launch preparation, authorization, checkout locking, and execution helpers."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ddev.ai.agent.registry import AgentProviderRegistry
from ddev.ai.config.errors import ConfigError
from ddev.ai.config.models import ResolvedFlow, RuntimeVariables
from ddev.ai.phases.registry import PhaseRegistry
from ddev.ai.run_events import RunEvents
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointReadError, resolve_resume_state
from ddev.ai.runtime.orchestrator import RunOutcome, RunOutcomeStatus
from ddev.ai.runtime.run_paths import RunPaths
from ddev.ai.tools.fs.file_access_policy import FileAccessPolicy
from ddev.cli.meta.ai.runs import ai_runs_dir, flow_slug, has_resumable_run

if sys.platform == "win32":  # pragma: no cover - Windows
    import msvcrt
else:
    import fcntl

if TYPE_CHECKING:
    from ddev.ai.config.engine import ResumeConfiguration
    from ddev.ai.runtime.orchestrator import PhaseOrchestrator


CHECKOUT_LOCK_FILENAME = ".checkout.lock"

_ACTIVE_CHECKOUTS: set[Path] = set()
_ACTIVE_CHECKOUTS_GUARD = threading.Lock()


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


class LaunchRefusalReason(StrEnum):
    """Machine-readable reason why a flow launch was refused."""

    RUN_EXISTS = "run_exists"
    CHECKOUT_BUSY = "checkout_busy"
    UNSAFE_TARGET = "unsafe_target"
    STALE_REPLACEMENT = "stale_replacement"
    NOT_RESUMABLE = "not_resumable"


class LaunchRefusedError(Exception):
    """Raised at the shared launch boundary when a launch is not permitted."""

    def __init__(
        self,
        reason: LaunchRefusalReason,
        message: str,
        *,
        run_dir: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.run_dir = run_dir


class RunTargetState(StrEnum):
    """Observed state of a flow's run directory."""

    ABSENT = "absent"
    EMPTY = "empty"
    PARTIAL = "partial"
    COMPLETED = "completed"
    UNRECOGNIZED = "unrecognized"


@dataclass(frozen=True)
class RunTargetSnapshot:
    """Immutable fingerprint of a reviewed run target for stale-replacement checks."""

    run_dir: Path
    state: RunTargetState
    fingerprint: str


@dataclass(frozen=True)
class RunTargetInspection:
    """Validated paths, occupancy classification, and snapshot of a flow target."""

    write_root: Path
    run_parent: Path
    run_dir: Path
    state: RunTargetState
    snapshot: RunTargetSnapshot

    @property
    def is_occupied(self) -> bool:
        """Return whether the target contains existing state that would be erased by a fresh run."""
        return self.state not in (RunTargetState.ABSENT, RunTargetState.EMPTY)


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
    mode: LaunchMode = LaunchMode.FRESH_ONLY
    replacement_snapshot: RunTargetSnapshot | None = None


def _validate_checkout_paths(repo_root: str | Path) -> tuple[Path, Path, Path]:
    """Validate checkout root, ``.ddev``, run root, and lock path without mutating the filesystem."""
    write_root = Path(repo_root).resolve()
    if not write_root.exists() or not write_root.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to launch in missing or non-directory checkout: {write_root}",
        )

    ddev_dir = write_root / ".ddev"
    if ddev_dir.is_symlink():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use symlinked .ddev directory: {ddev_dir}",
        )
    if ddev_dir.exists() and not ddev_dir.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use non-directory .ddev path: {ddev_dir}",
        )
    if not ddev_dir.resolve().is_relative_to(write_root):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use .ddev directory outside repository: {ddev_dir}",
        )

    run_root = ai_runs_dir(write_root)
    if run_root.is_symlink():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use AI run directory outside repository: {run_root}",
        )
    if run_root.exists() and not run_root.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use non-directory AI run root: {run_root}",
        )
    run_parent = run_root.resolve()
    if not run_parent.is_relative_to(write_root):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use AI run directory outside repository: {run_root}",
        )

    lock_path = run_root / CHECKOUT_LOCK_FILENAME
    if lock_path.is_symlink() or (lock_path.exists() and lock_path.is_dir()):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use unsafe checkout lock path: {lock_path}",
        )

    return write_root, run_root, run_parent


def _validate_target_paths(repo_root: str | Path, flow: ResolvedFlow) -> tuple[Path, Path, Path]:
    """Validate checkout and flow run-directory containment without creating directories."""
    write_root, run_root, run_parent = _validate_checkout_paths(repo_root)
    run_dir = run_root / flow_slug(flow)
    if run_dir.is_symlink():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use symlinked run directory: {run_dir}",
            run_dir=run_dir,
        )
    if not run_dir.resolve().is_relative_to(run_parent):
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use run directory outside the AI run directory: {run_dir}",
            run_dir=run_dir,
        )
    if run_dir.exists() and not run_dir.is_dir():
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use non-directory run target: {run_dir}",
            run_dir=run_dir,
        )
    return write_root, run_parent, run_dir


def _is_run_dir_nonempty(run_dir: Path) -> bool:
    """Return whether ``run_dir`` exists and has at least one entry, without reading file contents."""
    if not run_dir.exists():
        return False
    try:
        return next(run_dir.iterdir(), None) is not None
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error


def _classify_run_dir(flow: ResolvedFlow, run_dir: Path) -> RunTargetState:
    if not run_dir.exists():
        return RunTargetState.ABSENT
    if not _is_run_dir_nonempty(run_dir):
        return RunTargetState.EMPTY

    manager = CheckpointManager(RunPaths(run_dir))
    try:
        entries = manager.read()
        if not entries:
            return RunTargetState.UNRECOGNIZED
        completed, _frontier = resolve_resume_state(flow, manager)
    except (ConfigError, CheckpointReadError, AttributeError, UnicodeError, OSError):
        return RunTargetState.UNRECOGNIZED

    scheduled = {entry.phase for entry in flow.flow}
    if scheduled and completed == scheduled:
        return RunTargetState.COMPLETED
    return RunTargetState.PARTIAL


def _hash_directory_tree(root: Path, current: Path, digest: hashlib._Hash) -> None:
    entries = sorted(os.scandir(current), key=lambda entry: entry.name)
    for entry in entries:
        entry_path = Path(entry.path)
        rel = entry_path.relative_to(root).as_posix()
        if entry.is_symlink():
            digest.update(f"symlink:{rel}:{os.readlink(entry_path)}\n".encode())
        elif entry.is_dir(follow_symlinks=False):
            digest.update(f"dir:{rel}\n".encode())
            _hash_directory_tree(root, entry_path, digest)
        elif entry.is_file(follow_symlinks=False):
            with entry_path.open("rb") as handle:
                file_digest = hashlib.file_digest(handle, "sha256").hexdigest()
            digest.update(f"file:{rel}:{file_digest}\n".encode())
        else:
            digest.update(f"other:{rel}\n".encode())


def _fingerprint_run_dir(run_dir: Path, state: RunTargetState) -> str:
    if state is RunTargetState.ABSENT:
        return "absent"
    if state is RunTargetState.EMPTY:
        return "empty"
    digest = hashlib.sha256()
    digest.update(f"state:{state.value}\n".encode())
    try:
        _hash_directory_tree(run_dir, run_dir, digest)
    except OSError as error:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Cannot safely inspect run directory {run_dir}: {error}",
            run_dir=run_dir,
        ) from error
    return digest.hexdigest()


def inspect_run_target(flow: ResolvedFlow, *, repo_root: str | Path) -> RunTargetInspection:
    """Validate path safety, classify the run directory, and snapshot its current state."""
    write_root, run_parent, run_dir = _validate_target_paths(repo_root, flow)
    state = _classify_run_dir(flow, run_dir)
    snapshot = RunTargetSnapshot(
        run_dir=run_dir,
        state=state,
        fingerprint=_fingerprint_run_dir(run_dir, state),
    )
    return RunTargetInspection(
        write_root=write_root,
        run_parent=run_parent,
        run_dir=run_dir,
        state=state,
        snapshot=snapshot,
    )


class CheckoutLock:
    """Non-blocking exclusive checkout lock enforced both in-process and across OS processes."""

    def __init__(self, write_root: Path, fd: int) -> None:
        self._write_root = write_root
        self._fd: int | None = fd

    @classmethod
    def acquire(cls, repo_root: str | Path) -> CheckoutLock:
        """Acquire exclusive ownership of a checkout or fail promptly with ``CHECKOUT_BUSY``."""
        write_root, run_root, _run_parent = _validate_checkout_paths(repo_root)

        with _ACTIVE_CHECKOUTS_GUARD:
            if write_root in _ACTIVE_CHECKOUTS:
                raise LaunchRefusedError(
                    LaunchRefusalReason.CHECKOUT_BUSY,
                    f"Another Togo run is already active in checkout: {write_root}",
                )
            _ACTIVE_CHECKOUTS.add(write_root)

        fd: int | None = None
        try:
            run_root.mkdir(parents=True, exist_ok=True)
            _validate_checkout_paths(write_root)
            lock_path = run_root / CHECKOUT_LOCK_FILENAME
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(lock_path, flags, 0o600)
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.EISDIR):
                    raise LaunchRefusedError(
                        LaunchRefusalReason.UNSAFE_TARGET,
                        f"Refusing to use unsafe checkout lock path: {lock_path}",
                    ) from error
                raise

            _acquire_os_lock(fd, write_root)
        except BaseException:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            with _ACTIVE_CHECKOUTS_GUARD:
                _ACTIVE_CHECKOUTS.discard(write_root)
            raise

        return cls(write_root, fd)

    def release(self) -> None:
        """Release exclusive ownership of the checkout. Idempotent; keeps the lock file in place."""
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            _release_os_lock(fd)
        finally:
            try:
                os.close(fd)
            finally:
                with _ACTIVE_CHECKOUTS_GUARD:
                    _ACTIVE_CHECKOUTS.discard(self._write_root)

    def __enter__(self) -> CheckoutLock:
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


def _acquire_os_lock(fd: int, write_root: Path) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise LaunchRefusedError(
                LaunchRefusalReason.CHECKOUT_BUSY,
                f"Another Togo run is already active in checkout: {write_root}",
            ) from error
        return

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if isinstance(error, BlockingIOError) or error.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            raise LaunchRefusedError(
                LaunchRefusalReason.CHECKOUT_BUSY,
                f"Another Togo run is already active in checkout: {write_root}",
            ) from error
        raise


def _release_os_lock(fd: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _authorize_launch(prepared: PreparedFlowLaunch) -> None:
    """Verify path safety and launch-mode authorization against the live target directory."""
    _write_root, run_parent, run_dir = _validate_target_paths(prepared.write_root, prepared.flow)
    if run_parent != prepared.run_parent or run_dir != prepared.run_paths.root:
        raise LaunchRefusedError(
            LaunchRefusalReason.UNSAFE_TARGET,
            f"Refusing to use run directory {prepared.run_paths.root}: its location changed since preparation.",
            run_dir=prepared.run_paths.root,
        )

    match prepared.mode:
        case LaunchMode.FRESH_ONLY:
            if _is_run_dir_nonempty(run_dir):
                raise LaunchRefusedError(
                    LaunchRefusalReason.RUN_EXISTS,
                    f"Refusing to overwrite existing run state in {run_dir}.",
                    run_dir=run_dir,
                )
        case LaunchMode.REPLACE:
            inspection = inspect_run_target(prepared.flow, repo_root=prepared.write_root)
            if prepared.replacement_snapshot is None or inspection.snapshot != prepared.replacement_snapshot:
                raise LaunchRefusedError(
                    LaunchRefusalReason.STALE_REPLACEMENT,
                    f"Refusing to replace run directory {inspection.run_dir}: target state changed after review.",
                    run_dir=inspection.run_dir,
                )
        case LaunchMode.RESUME:
            resume_flow = prepared.resume.flow if prepared.resume is not None else prepared.flow
            try:
                resumable = has_resumable_run(resume_flow, run_parent)
            except OSError as error:
                raise LaunchRefusedError(
                    LaunchRefusalReason.UNSAFE_TARGET,
                    f"Cannot safely inspect run directory {run_dir}: {error}",
                    run_dir=run_dir,
                ) from error
            if not resumable:
                raise LaunchRefusedError(
                    LaunchRefusalReason.NOT_RESUMABLE,
                    f"Refusing to resume {run_dir}: no resumable incomplete run state exists.",
                    run_dir=run_dir,
                )


def _resolve_launch_mode(
    *,
    mode: LaunchMode | None,
    resume: bool,
    replacement_snapshot: RunTargetSnapshot | None,
) -> LaunchMode:
    if mode is None:
        resolved_mode = LaunchMode.RESUME if resume else LaunchMode.FRESH_ONLY
    else:
        if resume and mode is not LaunchMode.RESUME:
            raise ValueError(f"Conflicting launch arguments: resume=True cannot be combined with mode={mode.value!r}.")
        if not resume and mode is LaunchMode.RESUME:
            # Explicit mode=LaunchMode.RESUME is accepted even when resume kwarg is omitted.
            pass
        resolved_mode = mode

    if resolved_mode is LaunchMode.REPLACE:
        if replacement_snapshot is None:
            raise ValueError("Replacing an existing run requires a reviewed replacement_snapshot.")
    elif replacement_snapshot is not None:
        raise ValueError(f"replacement_snapshot is only valid for mode='replace', got mode={resolved_mode.value!r}.")

    return resolved_mode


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
    mode: LaunchMode | None = None,
    replacement_snapshot: RunTargetSnapshot | None = None,
) -> PreparedFlowLaunch:
    """Validate checkout containment and assemble dependencies for one flow launch."""
    resolved_mode = _resolve_launch_mode(
        mode=mode,
        resume=resume,
        replacement_snapshot=replacement_snapshot,
    )
    write_root, run_parent, run_dir = _validate_target_paths(repo_root, flow)

    variables: RuntimeVariables = dict(runtime_variables) if runtime_variables is not None else {}
    integration = variables.get("integration")
    if not isinstance(integration, str):
        raise ValueError(f"Flow {flow.name!r} must declare a required 'integration' input; got {integration!r}")

    is_resume = resolved_mode is LaunchMode.RESUME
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
        mode=resolved_mode,
        replacement_snapshot=replacement_snapshot,
    )


def build_orchestrator(
    prepared: PreparedFlowLaunch,
    events: RunEvents,
    *,
    grace_period: float | None = None,
    before_open_run_dir: Callable[[], None] | None = None,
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
    lock = CheckoutLock.acquire(prepared.write_root)
    try:
        _authorize_launch(prepared)
        outcome = await run_orchestrator(
            lambda events: build_orchestrator(
                prepared,
                events,
                grace_period=grace_period,
                before_open_run_dir=lambda: _authorize_launch(prepared),
            ),
            observe=observe,
        )
    finally:
        lock.release()

    if outcome.status is RunOutcomeStatus.FAILED:
        refusal = _extract_launch_refusal(outcome.error)
        if refusal is not None:
            raise refusal
    return outcome

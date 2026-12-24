# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Run-directory helpers: classify saved state and detect resumable runs."""

from __future__ import annotations

import hashlib
import re
from enum import StrEnum
from pathlib import Path

from ddev.ai.config.errors import ConfigError
from ddev.ai.config.models import ResolvedFlow
from ddev.ai.constants import TOGO_EXECUTIONS_DIR
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointReadError, resolve_resume_state
from ddev.ai.runtime.model_selection import SavedSelectionError
from ddev.ai.runtime.run_paths import RunPaths


class RunTargetState(StrEnum):
    """Observed state of a flow's run directory."""

    ABSENT = "absent"
    EMPTY = "empty"
    PARTIAL = "partial"
    COMPLETED = "completed"
    UNRECOGNIZED = "unrecognized"


def flow_slug(flow: ResolvedFlow) -> str:
    """Return a readable, collision-resistant filesystem slug for a flow."""
    return flow_name_slug(flow.name)


def flow_name_slug(name: str) -> str:
    name = name or "unnamed"
    readable = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "unnamed"
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{readable}-{digest}"


def ai_runs_dir(repo_root: str | Path) -> Path:
    """Return the shared run root below a repository."""
    return Path(repo_root) / ".ddev" / TOGO_EXECUTIONS_DIR


def resume_run_paths(runs_dir: Path, flow_name: str) -> RunPaths:
    run_dir = runs_dir / flow_name_slug(flow_name)
    if not run_dir.resolve().is_relative_to(runs_dir.resolve()):
        raise SavedSelectionError("The flow directory is outside the shared run directory.")
    return RunPaths(run_dir)


def is_run_dir_nonempty(run_dir: Path) -> bool:
    """Return whether ``run_dir`` exists and has at least one entry, without reading file contents."""
    return run_dir.exists() and next(run_dir.iterdir(), None) is not None


def inspect_run_dir_state(flow: ResolvedFlow, run_dir: Path) -> tuple[RunTargetState, set[str]]:
    """Classify ``run_dir`` and return its state along with reusable completed phases."""
    if not run_dir.exists():
        return RunTargetState.ABSENT, set()
    if not is_run_dir_nonempty(run_dir):
        return RunTargetState.EMPTY, set()

    manager = CheckpointManager(RunPaths(run_dir))
    try:
        if not manager.read():
            return RunTargetState.UNRECOGNIZED, set()
        completed, _frontier = resolve_resume_state(flow, manager)
    except (ConfigError, CheckpointReadError, AttributeError, UnicodeError, OSError):
        return RunTargetState.UNRECOGNIZED, set()

    scheduled = {entry.phase for entry in flow.flow}
    if not scheduled or completed == scheduled:
        return RunTargetState.COMPLETED, completed
    return RunTargetState.PARTIAL, completed


def flow_resume_state(flow: ResolvedFlow, runs_dir: Path) -> tuple[bool, set[str]]:
    """Return resume availability and the phases whose saved results can be reused.

    A run is resumable if it has checkpoint entries and at least one scheduled
    phase is incomplete. A finished run has no results that a fresh launch can reuse.
    """
    run_dir = runs_dir / flow_slug(flow)
    if not run_dir.resolve().is_relative_to(runs_dir.resolve()):
        return False, set()
    try:
        state, completed = inspect_run_dir_state(flow, run_dir)
    except OSError:
        return False, set()
    if state is not RunTargetState.PARTIAL:
        return False, set()
    return True, completed


def has_resumable_run(flow: ResolvedFlow, runs_dir: Path) -> bool:
    """Return whether an incomplete run exists for the flow."""
    resumable, _completed = flow_resume_state(flow, runs_dir)
    return resumable


def resume_completed_phases(flow: ResolvedFlow, runs_dir: Path) -> set[str]:
    """Return dependency-closed completed phases from the flow checkpoint."""
    manager = CheckpointManager(RunPaths(runs_dir / flow_slug(flow)))
    completed, _frontier = resolve_resume_state(flow, manager)
    return completed

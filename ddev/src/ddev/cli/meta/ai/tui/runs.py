# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
"""Run-directory helpers: detect whether a resumable run exists for a flow."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ddev.ai.config.errors import ConfigError
from ddev.ai.config.models import ResolvedFlow
from ddev.ai.constants import TOGO_EXECUTIONS_DIR
from ddev.ai.runtime.checkpoints import CheckpointManager, CheckpointReadError, resolve_resume_state
from ddev.ai.runtime.manifest import MANIFEST_NAME, RunManifest, SavedSelectionError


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


def read_run_manifest(runs_dir: Path, flow_name: str) -> RunManifest | None:
    run_dir = runs_dir / flow_name_slug(flow_name)
    if not run_dir.resolve().is_relative_to(runs_dir.resolve()):
        raise SavedSelectionError("The flow directory is outside the shared run directory.")
    return RunManifest.read(run_dir)


def has_resumable_run(flow: ResolvedFlow, runs_dir: Path) -> bool:
    """Return True if an incomplete run exists for *flow*.

    A run with a manifest can be resumed before its first checkpoint. Legacy runs
    need a non-empty checkpoint. In both cases, at least one phase must be incomplete.

    Args:
        flow: The flow to check.
        runs_dir: Base directory that contains per-flow run sub-directories.
    """
    run_dir = runs_dir / flow_slug(flow)
    if not run_dir.resolve().is_relative_to(runs_dir.resolve()):
        return False
    manager = CheckpointManager(run_dir / "checkpoints.yaml")
    try:
        if not (run_dir / MANIFEST_NAME).exists() and not manager.read():
            return False
        completed, _frontier = resolve_resume_state(flow, manager)
    except (ConfigError, CheckpointReadError, AttributeError, UnicodeError):
        return False

    scheduled = {entry.phase for entry in flow.flow}
    return completed != scheduled


def resume_completed_phases(flow: ResolvedFlow, runs_dir: Path) -> set[str]:
    """Return dependency-closed completed phases from the flow checkpoint."""
    manager = CheckpointManager(runs_dir / flow_slug(flow) / "checkpoints.yaml")
    completed, _frontier = resolve_resume_state(flow, manager)
    return completed

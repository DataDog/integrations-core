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
from ddev.ai.runtime.checkpoints import CheckpointManager, resolve_resume_state


def flow_slug(flow: ResolvedFlow) -> str:
    """Return a readable, collision-resistant filesystem slug for a flow."""
    name = flow.name or "unnamed"
    readable = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "unnamed"
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"{readable}-{digest}"


def ai_runs_dir(repo_root: str | Path) -> Path:
    """Return the shared run root below a repository."""
    return Path(repo_root) / ".ddev" / TOGO_EXECUTIONS_DIR


def flow_resume_state(flow: ResolvedFlow, runs_dir: Path) -> tuple[bool, set[str]]:
    """Return resume availability and the phases whose saved results can be reused.

    A run is resumable if its checkpoint is non-empty and the orchestrator's
    resume logic finds that not all scheduled phases are complete. A finished
    run has no results that a fresh launch can reuse.
    """
    manager = CheckpointManager(runs_dir / flow_slug(flow) / "checkpoints.yaml")
    try:
        checkpoints = manager.read()
    except Exception:
        return False, set()

    if not checkpoints:
        return False, set()

    try:
        completed, _frontier = resolve_resume_state(flow, manager)
    except ConfigError:
        return False, set()

    scheduled = {entry.phase for entry in flow.flow}
    if completed == scheduled:
        return False, set()
    return True, completed


def has_resumable_run(flow: ResolvedFlow, runs_dir: Path) -> bool:
    """Return whether an incomplete run exists for the flow."""
    resumable, _completed = flow_resume_state(flow, runs_dir)
    return resumable


def resume_completed_phases(flow: ResolvedFlow, runs_dir: Path) -> set[str]:
    """Return dependency-closed completed phases from the flow checkpoint."""
    manager = CheckpointManager(runs_dir / flow_slug(flow) / "checkpoints.yaml")
    completed, _frontier = resolve_resume_state(flow, manager)
    return completed

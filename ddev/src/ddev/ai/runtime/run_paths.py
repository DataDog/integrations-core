# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class RunPaths:
    """Names every file and directory inside one run directory.

    It only computes paths: it never reads, creates or deletes anything. Properties and phase files
    belong to the run and survive a resume; methods that take an `execution_id` belong to one launch
    or resume. Where the run directory lives is the caller's choice.
    """

    root: Path

    @property
    def checkpoints_file(self) -> Path:
        return self.root / "checkpoints.yaml"

    @property
    def model_selection_file(self) -> Path:
        return self.root / "model-selection.json"

    @property
    def agent_logs_dir(self) -> Path:
        """Root of the agent logs, one `<role>/<owner_id>.jsonl` per agent."""
        return self.root

    def phase_file(self, phase_id: str, name: str) -> Path:
        """A file that belongs to one phase, such as its memory or a sidecar artifact."""
        return self.root / f"{phase_id}_{name}"

    def memory_file(self, phase_id: str) -> Path:
        return self.phase_file(phase_id, "memory.md")

    @property
    def artifacts_dir(self) -> Path:
        """Root of the files tools keep for the whole run."""
        return self.root / "artifacts"

    def execution_dir(self, execution_id: str) -> Path:
        """Root of the files tools keep for one launch or resume."""
        return self.root / "executions" / execution_id


def new_execution_id() -> str:
    """A sortable, unique ID for one launch or resume of a run."""
    return f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
